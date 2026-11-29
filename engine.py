# -*- coding: utf-8 -*-
"""
subtitle_translator/engine.py
核心引擎：本地语音识别(faster-whisper) + Ollama 大模型翻译 + SRT 输出

设计目标：
1. 完全离线（仅首次下载 Whisper 模型需要联网）
2. 翻译保持编号与条数一致，对大模型输出做健壮解析
3. 模型复用，支持批量文件处理
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import requests

try:
    from faster_whisper import WhisperModel
except ImportError:  # 允许未安装依赖时导入本模块，由 GUI 给出提示
    WhisperModel = None

try:
    import av  # PyAV 自带 FFmpeg 库，用于读取视频内封装的字幕轨
except ImportError:
    av = None


# 可处理的音视频扩展名
MEDIA_EXTENSIONS = {
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".m4v", ".wmv", ".mpg", ".mpeg",
    ".mp3", ".wav", ".m4a", ".flac", ".aac", ".ogg", ".opus", ".wma",
}

# 常见视频容器扩展名（只有视频才可能封装字幕轨）
VIDEO_EXTENSIONS = {
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".m4v", ".wmv", ".mpg", ".mpeg",
}

# 可直接解码为文字的字幕编码；PGS/DVD 等图像字幕无法转文本，需跳过
TEXT_SUBTITLE_CODECS = {
    "subrip", "srt", "ass", "ssa", "mov_text", "text", "webvtt", "eia_608", "eia_708",
}

# Whisper 语言代码 -> Ollama prompt 中使用的自然语言名称
LANG_NAMES = {
    "auto": "the detected source language",
    "zh": "Simplified Chinese", "zh-CN": "Simplified Chinese", "en": "English",
    "ja": "Japanese", "ko": "Korean", "fr": "French", "de": "German",
    "es": "Spanish", "ru": "Russian", "it": "Italian", "pt": "Portuguese",
    "ar": "Arabic", "th": "Thai", "vi": "Vietnamese", "id": "Indonesian",
    "hi": "Hindi", "tr": "Turkish", "nl": "Dutch", "pl": "Polish",
}

LogFn = Callable[[str], None]


# ---------------------------------------------------------------------------
# 数据结构与 SRT 工具
# ---------------------------------------------------------------------------
@dataclass
class Segment:
    index: int
    start: float
    end: float
    text: str
    translated: str = ""


def srt_time(t: float) -> str:
    """秒 -> SRT 时间戳 HH:MM:SS,mmm"""
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1_000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_srt(segments: list[Segment], path: Path, mode: str) -> Path:
    """写出 SRT。mode: source / translation / bilingual"""
    blocks = []
    for seg in segments:
        header = f"{seg.index}\n{srt_time(seg.start)} --> {srt_time(seg.end)}\n"
        if mode == "source":
            body = seg.text
        elif mode == "translation":
            body = seg.translated or "[未翻译]"
        elif mode == "bilingual":
            body = f"{seg.text}\n{seg.translated}" if seg.translated else f"{seg.text}\n[未翻译]"
        else:
            body = seg.text
        blocks.append(f"{header}{body}\n")
    path.write_text("\n".join(blocks), encoding="utf-8-sig")
    return path


# ---------------------------------------------------------------------------
# 内嵌字幕提取（PyAV，无需外部 ffmpeg 可执行文件）
# ---------------------------------------------------------------------------
_ASS_TAG = re.compile(r"\{[^}]*\}")
_HTML_TAG = re.compile(r"<[^>]+>")


def clean_subtitle_text(raw: str) -> str:
    """清理 ASS/SSA 样式标记、换行转义与 HTML 标签，保留纯文字。"""
    if not raw:
        return ""
    text = _ASS_TAG.sub("", raw)
    text = text.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
    text = _HTML_TAG.sub("", text)
    for entity, repl in (("&nbsp;", " "), ("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">")):
        text = text.replace(entity, repl)
    lines = [ln.strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln).strip()


def _subtitle_raw_text(sub) -> str:
    """兼容 PyAV 各版本的字幕帧字段。"""
    for attr in ("dialogue", "text"):
        val = getattr(sub, attr, None)
        if isinstance(val, bytes) and val.strip():
            return val.decode("utf-8", "replace")
        if isinstance(val, str) and val.strip():
            return val
    ass_line = getattr(sub, "ass", None)
    if isinstance(ass_line, bytes):
        ass_line = ass_line.decode("utf-8", "replace")
    if isinstance(ass_line, str):
        parts = ass_line.split(",", 9)
        if len(parts) >= 10:
            return parts[9]
    return ""


def _decode_subtitle_track(
    path: Path, stream_index: int, log: LogFn, should_stop: Callable[[], bool]
) -> list[Segment]:
    """解码指定字幕轨，返回带时间戳的 Segment 列表。"""
    out: list[Segment] = []
    container = av.open(str(path))
    try:
        stream = next((s for s in container.streams if s.index == stream_index), None)
        if stream is None:
            return []
        time_base = float(stream.time_base) if stream.time_base else 0.001
        for packet in container.demux(stream):
            if should_stop():
                break
            if packet.pts is None:
                continue
            start = float(packet.pts) * time_base
            duration = float(packet.duration or 0) * time_base
            for sub in packet.decode():
                text = clean_subtitle_text(_subtitle_raw_text(sub))
                if not text:
                    continue
                end = start + duration if duration > 0 else start + 2.0
                out.append(Segment(len(out) + 1, start, end, text))
    finally:
        container.close()
    return out


def extract_embedded_subtitles(
    path: Path,
    log: LogFn = print,
    should_stop: Callable[[], bool] = lambda: False,
) -> tuple[list[Segment], Optional[tuple[int, str, str]]]:
    """
    提取视频内封装的字幕轨。返回 (segments, 使用的轨道信息)。
    多轨时选解码条目最多的文本轨；图像字幕（如 PGS）会跳过。
    未找到可用字幕时返回 ([], None)，由调用方回退到语音识别。
    """
    if av is None:
        return [], None
    if path.suffix.lower() not in VIDEO_EXTENSIONS:
        return [], None
    try:
        probe = av.open(str(path))
        candidates: list[tuple[int, str, str]] = []
        for stream in probe.streams:
            if stream.type != "subtitle":
                continue
            codec = stream.codec_context.name
            title = stream.metadata.get("title", "") or ""
            lang = stream.metadata.get("language", "") or ""
            if codec.lower() in TEXT_SUBTITLE_CODECS:
                candidates.append((stream.index, codec, title or lang))
            else:
                log(f"跳过图像字幕轨 {stream.index}（{codec}，无法直接提取文字）")
        probe.close()
    except Exception as exc:
        log(f"探测字幕轨失败：{exc}")
        return [], None

    if not candidates:
        return [], None

    best_segments: list[Segment] = []
    best_track: Optional[tuple[int, str, str]] = None
    for index, codec, title in candidates:
        if should_stop():
            break
        try:
            segs = _decode_subtitle_track(path, index, log, should_stop)
        except Exception as exc:
            log(f"字幕轨 {index}（{codec}）解码失败：{exc}")
            continue
        label = f"{title} " if title else ""
        log(f"字幕轨 {index}（{label}{codec}）提取 {len(segs)} 条")
        # 条数相同时优先纯文本 srt/subrip（无 ASS 样式残留）
        plain = codec.lower() in ("srt", "subrip", "mov_text")
        best_plain = best_track and best_track[1].lower() in ("srt", "subrip", "mov_text")
        if len(segs) > len(best_segments) or (len(segs) == len(best_segments) and plain and not best_plain):
            best_segments, best_track = segs, (index, codec, title)

    return best_segments, best_track


# ---------------------------------------------------------------------------
# 语音识别（faster-whisper，模型复用）
# ---------------------------------------------------------------------------
class Transcriber:
    def __init__(self):
        if WhisperModel is None:
            raise RuntimeError("未安装 faster-whisper，请先执行：pip install faster-whisper")
        self._models: dict[tuple, object] = {}

    def _get_model(self, size: str, device: str, compute_type: str, log: LogFn):
        key = (size, device, compute_type)
        if key not in self._models:
            log(f"加载语音模型 {size}（{device}/{compute_type}）…")
            # 先用本地缓存离线加载：已下载的模型秒开且完全不发网络请求。
            # 只有缓存不存在时才联网下载，避免每次启动都因检查更新而卡在代理/网络错误上。
            try:
                self._models[key] = WhisperModel(
                    model_size_or_path=size,
                    device=device,
                    compute_type=compute_type,
                    local_files_only=True,
                )
                log(f"语音模型 {size} 已从本地缓存加载（未联网）。")
            except Exception as offline_exc:
                log(f"本地缓存未命中或不可用（{offline_exc}），尝试联网下载 {size}…")
                self._models[key] = WhisperModel(
                    model_size_or_path=size,
                    device=device,
                    compute_type=compute_type,
                )
                log(f"语音模型 {size} 下载并加载完成，之后将直接复用本地缓存。")
        return self._models[key]

    def transcribe(
        self,
        path: Path,
        model_size: str,
        device: str,
        compute_type: str,
        language: str,
        log: LogFn,
        vad_filter: bool = True,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> tuple[list[Segment], object]:
        model = self._get_model(model_size, device, compute_type, log)
        lang = None if language in ("auto", "", None) else language
        log(f"开始语音识别：{path.name}")
        segments, info = model.transcribe(
            str(path),
            language=lang,
            beam_size=5,
            vad_filter=vad_filter,
        )
        out: list[Segment] = []
        for seg in segments:
            if should_stop():
                break
            text = (seg.text or "").strip()
            if text:
                out.append(Segment(len(out) + 1, seg.start, seg.end, text))
        return out, info


# ---------------------------------------------------------------------------
# 翻译器：基类 + Ollama / OpenAI 兼容两种后端
# ---------------------------------------------------------------------------
_NUMBERED = re.compile(r"^\s*(\d{1,4})\s*[.、)）:：]\s*(.*)$")
# 部分翻译模型会用字母 N 代替数字作为编号占位符（如 "N. 译文"），需剥离
_N_PREFIX = re.compile(r"^\s*[Nn]\s*[.、)）:：]\s*")


def _strip_n_prefix(text: str) -> str:
    return _N_PREFIX.sub("", text, count=1).strip()


def _parse_numbered(text: str, expected: int) -> Optional[list[str]]:
    found: dict[int, str] = {}
    for line in text.splitlines():
        m = _NUMBERED.match(line)
        if not m:
            continue
        idx = int(m.group(1))
        if 1 <= idx <= expected and idx not in found:
            found[idx] = m.group(2).strip()
    if len(found) != expected:
        return None
    return [found[i] for i in range(1, expected + 1)]


def _parse_plain_lines(text: str, expected: int) -> Optional[list[str]]:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) != expected:
        return None
    result = []
    for ln in lines:
        m = _NUMBERED.match(ln)
        result.append(m.group(2).strip() if m else _strip_n_prefix(ln))
    return result


class BaseTranslator:
    """翻译器基类：通用的分批、解析、重试与 SRT 对齐逻辑。"""

    SYSTEM_PROMPT = (
        "You are a professional subtitle translator. "
        "Output only the requested numbered translation lines. "
        "Never include explanations, notes, the source text, or any extra text."
    )

    def __init__(self, url: str, model: str, batch_size: int = 20,
                 temperature: float = 0.2, num_ctx: int = 4096, timeout: int = 180,
                 retries: int = 3, api_key: str = ""):
        self.url = url.rstrip("/")
        self.model = model
        self.api_key = api_key or ""
        self.batch_size = max(1, batch_size)
        self.temperature = temperature
        self.num_ctx = num_ctx
        self.timeout = timeout
        self.retries = max(1, retries)

    def check_model(self) -> tuple[bool, str]:
        """启动前校验模型是否可用。返回 (是否可用, 提示信息)。"""
        raise NotImplementedError

    def _chat(self, user_prompt: str) -> str:
        """向模型发送一次请求并返回文本。"""
        raise NotImplementedError

    def _build_prompt(self, numbered: str, target_name: str, source_name: str, glossary: str) -> str:
        glossary_part = f"\nGlossary (must follow): {glossary}\n" if glossary else ""
        return (
            f"Translate the following numbered subtitle lines from {source_name} into {target_name}.\n"
            "Rules:\n"
            "1. Keep exactly the same numbering and number of lines; do not merge or split lines.\n"
            "2. Output only one line per item, formatted as 'N. translation'.\n"
            "3. Keep the translation concise and natural for video subtitles.\n"
            f"{glossary_part}\n"
            f"{numbered}\n"
        )

    def translate_segments(
        self,
        segments: list[Segment],
        target_lang: str,
        source_lang: str = "auto",
        glossary: str = "",
        log: LogFn = print,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> list[Segment]:
        target_name = LANG_NAMES.get(target_lang, target_lang)
        source_name = LANG_NAMES.get(source_lang, source_lang or "auto")
        total = len(segments)
        done = 0
        batch_no = 0
        failed_count = 0

        for start in range(0, total, self.batch_size):
            if should_stop():
                log("翻译已停止。")
                break
            batch_no += 1
            chunk = segments[start:start + self.batch_size]
            numbered = "\n".join(f"{seg.index}. {seg.text}" for seg in chunk)
            prompt = self._build_prompt(numbered, target_name, source_name, glossary)

            translations: Optional[list[str]] = None
            try:
                raw = self._chat(prompt)
                translations = _parse_numbered(raw, len(chunk)) or _parse_plain_lines(raw, len(chunk))
                if translations is None:
                    log(f"第 {batch_no} 批输出格式异常（期望 {len(chunk)} 条），尝试逐条翻译…")
            except Exception as exc:  # 单批失败不影响整个任务
                log(f"第 {batch_no} 批翻译请求失败：{exc}")

            if translations is None:
                translations = []
                for seg in chunk:
                    if should_stop():
                        break
                    one_prompt = self._build_prompt(f"1. {seg.text}", target_name, source_name, glossary)
                    try:
                        raw_one = self._chat(one_prompt).strip()
                        m = _NUMBERED.match(raw_one)
                        translations.append(m.group(2).strip() if m else _strip_n_prefix(raw_one))
                    except Exception as exc:
                        log(f"  [错误] 第 {seg.index} 条翻译失败：{exc}")
                        failed_count += 1
                        translations.append("")
                while len(translations) < len(chunk):
                    translations.append("")

            # 关键：翻译失败时不再用原文冒充译文，保留空串以便日志和输出明确体现。
            for seg, tr in zip(chunk, translations):
                seg.translated = tr.strip()

            done += len(chunk)
            log(f"翻译进度 {done}/{total}（第 {batch_no} 批，{len(chunk)} 条）")

        if failed_count:
            log(f"[警告] 共有 {failed_count} 条翻译失败，这些条目的译文为空。请检查日志中的错误原因。")
        else:
            log(f"翻译完成：{total} 条全部成功。")

        return segments


class OllamaTranslator(BaseTranslator):
    """Ollama 本地服务：/api/tags 校验，/api/chat 翻译。"""

    def check_model(self) -> tuple[bool, str]:
        try:
            resp = requests.get(f"{self.url}/api/tags", timeout=10)
            resp.raise_for_status()
            models = [m.get("name", "") for m in resp.json().get("models", [])]
        except Exception as exc:
            return False, f"无法连接 Ollama（{self.url}）：{exc}"
        if not models:
            return False, "Ollama 中没有任何已安装的模型，请先执行 ollama pull 下载模型。"
        if self.model in models:
            return True, ""
        if f"{self.model}:latest" in models:
            self.model = f"{self.model}:latest"
            return True, f"模型 {self.model} 已自动补全为 {self.model}"
        return False, (
            f"模型 '{self.model}' 未在 Ollama 中安装。已安装的模型：{', '.join(models)}。"
            "请在配置对话框里把“模型名”改成上方列表中的名称。"
        )

    def _chat(self, user_prompt: str) -> str:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": self.SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            "stream": False,
            "options": {
                "temperature": self.temperature,
                "top_p": 0.9,
                "num_ctx": self.num_ctx,
            },
        }
        last_exc: Exception | None = None
        for attempt in range(1, self.retries + 1):
            try:
                resp = requests.post(f"{self.url}/api/chat", json=payload, timeout=self.timeout)
                resp.raise_for_status()
                data = resp.json()
                if data.get("error"):
                    raise RuntimeError(f"Ollama 返回错误：{data['error']}")
                content = (data.get("message") or {}).get("content", "") or data.get("response", "") or ""
                if not content.strip():
                    raise RuntimeError("模型返回空内容")
                return content
            except Exception as exc:
                last_exc = exc
                if attempt < self.retries:
                    time.sleep(0.8 * attempt)
        raise RuntimeError(f"请求失败（已重试 {self.retries} 次）：{last_exc}")


class OpenAICompatibleTranslator(BaseTranslator):
    """OpenAI 兼容 API：/v1/models 校验，/v1/chat/completions 翻译。

    适用于 OpenAI、DeepSeek、通义、Moonshot、vLLM、LocalAI 等兼容服务。
    """

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def check_model(self) -> tuple[bool, str]:
        try:
            resp = requests.get(f"{self.url}/models", headers=self._headers(), timeout=10)
            resp.raise_for_status()
            models = [m.get("id", "") for m in resp.json().get("data", [])]
        except Exception as exc:
            # 部分兼容服务不提供 /models 接口，放行并提示，避免误判为不可用
            return True, f"无法获取模型列表（{exc}），将直接尝试使用所填模型名。"
        if models and self.model not in models:
            return True, (
                f"注意：模型列表中未找到 '{self.model}'（可用：{', '.join(models[:8])}），"
                "仍将按所填名称发起请求。"
            )
        return True, ""

    def _chat(self, user_prompt: str) -> str:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": self.SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": self.temperature,
            "top_p": 0.9,
            "stream": False,
        }
        last_exc: Exception | None = None
        for attempt in range(1, self.retries + 1):
            try:
                resp = requests.post(
                    f"{self.url}/chat/completions", json=payload,
                    headers=self._headers(), timeout=self.timeout,
                )
                resp.raise_for_status()
                data = resp.json()
                if data.get("error"):
                    raise RuntimeError(f"API 返回错误：{data['error']}")
                choices = data.get("choices") or []
                if not choices:
                    raise RuntimeError("API 返回空 choices")
                content = (choices[0].get("message") or {}).get("content", "") or ""
                if not content.strip():
                    raise RuntimeError("模型返回空内容")
                return content
            except Exception as exc:
                last_exc = exc
                if attempt < self.retries:
                    time.sleep(0.8 * attempt)
        raise RuntimeError(f"请求失败（已重试 {self.retries} 次）：{last_exc}")


def build_translator(model_cfg: dict) -> BaseTranslator:
    """根据模型配置创建翻译器实例。type: ollama / openai。"""
    common = dict(
        url=str(model_cfg.get("url", "")).strip(),
        model=str(model_cfg.get("model", "")).strip(),
        batch_size=int(model_cfg.get("batch_size", 20) or 20),
        temperature=float(model_cfg.get("temperature", 0.2) or 0.2),
        num_ctx=int(model_cfg.get("num_ctx", 4096) or 4096),
        timeout=int(model_cfg.get("timeout", 180) or 180),
        api_key=str(model_cfg.get("api_key", "") or "").strip(),
    )
    kind = str(model_cfg.get("type", "ollama") or "ollama").lower()
    if kind in ("openai", "openai-compatible", "openai_compatible"):
        return OpenAICompatibleTranslator(**common)
    return OllamaTranslator(**common)


# ---------------------------------------------------------------------------
# 单文件完整流程
# ---------------------------------------------------------------------------
def process_file(
    path: Path,
    cfg: dict,
    transcriber: Transcriber,
    translator: Optional[BaseTranslator],
    log: LogFn = print,
    should_stop: Callable[[], bool] = lambda: False,
) -> list[Path]:
    """处理一个文件，返回生成的 SRT 路径列表。"""
    segments: list[Segment] = []
    detected_lang = "auto"

    # 优先提取视频内封装的字幕轨：有字幕时完全跳过语音识别，快且准确。
    if cfg.get("prefer_embedded_subtitle", True):
        log(f"检查 {path.name} 是否封装了字幕轨…")
        segments, track = extract_embedded_subtitles(path, log=log, should_stop=should_stop)
        if segments:
            index, codec, title = track
            label = f"（{title}）" if title else ""
            log(f"使用内嵌字幕轨 {index} {codec}{label}，共 {len(segments)} 条；跳过语音识别。")
        else:
            log("未找到可用的内嵌字幕，回退到语音识别。")

    if not segments:
        segments, info = transcriber.transcribe(
            path=path,
            model_size=cfg.get("whisper_model", "large-v3"),
            device=cfg.get("device", "cpu"),
            compute_type=cfg.get("compute_type", "int8"),
            language=cfg.get("source_language", "auto"),
            log=log,
            vad_filter=cfg.get("vad_filter", True),
            should_stop=should_stop,
        )
        if not segments:
            log(f"未识别到语音内容：{path.name}")
            return []
        detected_lang = getattr(info, "language", None) or "auto"
        log(f"语音识别完成：{len(segments)} 条，语言 {detected_lang}")

    if cfg.get("enable_translation", True) and translator is not None:
        src = detected_lang if cfg.get("source_language", "auto") == "auto" else cfg["source_language"]
        translator.translate_segments(
            segments,
            target_lang=cfg.get("target_language", "zh-CN"),
            source_lang=src,
            glossary=cfg.get("glossary", ""),
            log=log,
            should_stop=should_stop,
        )

    output_dir = Path(cfg["output_dir"]) if cfg.get("output_dir") else path.parent
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = path.stem
    mode = cfg.get("output_mode", "bilingual")
    written: list[Path] = []

    if mode in ("source", "all"):
        written.append(write_srt(segments, output_dir / f"{stem}.src.srt", "source"))
    if mode in ("translation", "all") and cfg.get("enable_translation", True):
        written.append(write_srt(segments, output_dir / f"{stem}.trans.srt", "translation"))
    if mode in ("bilingual", "all"):
        written.append(write_srt(segments, output_dir / f"{stem}.bilingual.srt", "bilingual"))

    for p in written:
        log(f"已生成：{p}")
    return written
