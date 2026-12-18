"""Offline English → Simplified Chinese for prose displayed in the operator console."""

import hashlib
import logging
import re
import textwrap
from functools import lru_cache
from threading import Lock

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)
_load_lock = Lock()
_han = re.compile(r"[\u3400-\u9fff]")
_address = re.compile(
    r"https?://\S+|www\.\S+|\b[\w.-]+\.[a-z]{2,}/\S*|(?<!\S)\S*@\S+|\[邮箱见原文\]",
    re.IGNORECASE,
)
_identifier = re.compile(r"[\w.-]+(?:/[\w.-]+)+|[\w.-]+\.[a-zA-Z]{2,}")

# Reviewed wording for ambiguous project taglines and contact preferences. Match
# whole sentences only: an edit (especially a negation) must not reuse an old gloss.
_reviewed = {
    "Reverse engineer anything, Reimagine everything.": "逆向分析万物，重新构想一切。",
    "RE anything from app behavior down to native binaries.": "从应用行为到底层原生二进制文件，都能进行逆向分析。",
    "The AI that really does things.": "真正能帮你做事的 AI。",
    "Any OS.": "支持任意操作系统。",
    "Any Platform.": "适用于各种平台。",
    "The lobster way.": "这就是龙虾的做事方式。",
    "An agentic skills framework & software development methodology that works.": "一套实用的智能体技能框架与软件开发方法。",
    "The agent that grows with you": "与你一起成长的智能体。",
    "Firecrawl is the knowledge infrastructure to make your agents smarter.": "Firecrawl 为智能体提供知识基础设施，让它们更聪明。",
    "It connects your agents to the web, and to Alexandria, our library of everything else.": "它让智能体接入互联网，还能访问收录其他各类资料的 Alexandria 知识库。",
    "No DMs.": "请勿私信。",
    "No DMs please.": "请勿私信。",
    "DMs closed.": "不接受私信。",
    "DMs are closed.": "不接受私信。",
    "Do not contact me.": "请勿联系我。",
    "Please open an issue instead.": "请改为提交 Issue。",
    "Feel free to reach out.": "欢迎随时联系我。",
    "Open to collaboration.": "欢迎合作。",
    "Hello world": "你好，世界。",
}
_reviewed = {key.rstrip(".").casefold(): value for key, value in _reviewed.items()}


@lru_cache(maxsize=2)
def _engine(direction="en_zh"):
    # Workers and minimal Django installations can run without the model.
    root = settings.BASE_DIR / ".models" / f"translate-{direction}-1_9"
    try:
        import ctranslate2
        import sentencepiece

        tokenizer = sentencepiece.SentencePieceProcessor(model_file=str(root / "sentencepiece.model"))
        translator = ctranslate2.Translator(
            str(root / "model"), device="cpu", compute_type="int8", intra_threads=2
        )
        return tokenizer, translator
    except (ImportError, OSError, RuntimeError, ValueError):
        logger.warning("本地英中翻译不可用，请检查翻译依赖与模型文件。")
        return None


def _translate(parts, reverse=False):
    with _load_lock:
        engine = _engine("zh_en") if reverse else _engine()
    if not engine:
        return []
    tokenizer, translator = engine
    rows = translator.translate_batch(
        tokenizer.encode(parts, out_type=str),
        beam_size=3,
        max_batch_size=12,
        max_decoding_length=256,
        no_repeat_ngram_size=4,
        disable_unk=True,
    )
    return [tokenizer.decode(row.hypotheses[0]).replace("▁", " ").strip() for row in rows]


def english_draft(text):
    if not text or not _han.search(text) or len(text) > 2000:
        return ""
    try:
        parts = [
            piece
            for line in text.splitlines()
            for sentence in re.split(r"(?<=[。！？])", line)
            for piece in textwrap.wrap(sentence, width=90)
        ]
        if len(parts) > 40:
            return ""
        converted = _translate(parts, reverse=True)
        if not converted or len(converted) != len(parts):
            return ""
        return " ".join(converted)
    except (RuntimeError, ValueError, OSError):
        return ""


def chinese(value, *, private=False):
    """Return only an actual translation. Never persist messages or send text off-host."""
    if not isinstance(value, str) or not value or len(value) > 4000:
        return ""
    text = " ".join(_address.sub(" ", value).split())
    if _han.search(text) or _identifier.fullmatch(text) or len(re.findall(r"\b[a-zA-Z]+\b", text)) < 2:
        return ""
    key = "atlas:zh:" + hashlib.sha256(text.encode()).hexdigest()
    if not private and (hit := cache.get(key)) is not None:
        return hit

    # Keep sentence boundaries so short taglines aren't dropped by the model.
    parts = [
        part
        for sentence in re.split(r"(?<=[.!?])\s+", text)
        for part in textwrap.wrap(sentence, width=240, break_on_hyphens=False)
        if re.search(r"[a-zA-Z]", part) and not re.fullmatch(r"[\w.-]+:", part)
    ]
    if not parts or len(parts) > 40:
        return ""
    translated = {part: _reviewed.get(part.rstrip(".").casefold()) for part in parts}
    pending = [part for part, result in translated.items() if not result]
    if pending:
        try:
            translated.update(zip(pending, _translate(pending)))
        except (RuntimeError, ValueError, OSError):
            logger.warning("本地翻译失败，保留英文原文。")
            return ""
    if not all(translated.values()):
        return ""
    result = "".join(translated[part] for part in parts)
    result = re.sub(r",\s*(?=[\u3400-\u9fff])", "，", result)
    result = re.sub(r"\.(?=[\u3400-\u9fff]|$)", "。", result)
    result = re.sub(r"\s+([。！？，])", r"\1", result)
    if not _han.search(result):
        return ""
    if not private:
        cache.set(key, result, 600)
    return result
