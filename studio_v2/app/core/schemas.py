# -*- coding: utf-8 -*-
"""Контрактные схемы ядра: правки, события прогресса, конфиг задачи, смета.

Структуры намеренно совместимы с прежними dict-пейлоадами WebBridge:
``to_dict()`` возвращает те же ключи, что раньше ходили через pywebview.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class EditItem:
    """Одна предложенная правка (карточка «Было → Стало»)."""

    id: str = ""
    kind: str = ""
    category: str = ""
    p_idx: int | None = None
    before: str = ""
    after: str = ""
    span_before: str = ""
    span_after: str = ""
    decision: str = "pending"
    confidence: str = ""
    reason: str = ""
    summary: str = ""
    chapter: str = ""
    group_key: str = ""
    group_label: str = ""
    search_text: str = ""
    context_before: str = ""
    context_after: str = ""
    revertible: bool = False
    before_html: str = ""
    after_html: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "EditItem":
        data = dict(data or {})
        known = {f for f in cls.__dataclass_fields__ if f != "extra"}  # type: ignore[attr-defined]
        extra = {k: v for k, v in data.items() if k not in known}
        kwargs = {k: data[k] for k in known if k in data}
        return cls(extra=extra, **kwargs)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = dict(self.extra)
        for name in (
            "id", "kind", "category", "p_idx", "before", "after",
            "span_before", "span_after", "decision", "confidence", "reason",
            "summary", "chapter", "group_key", "group_label", "search_text",
            "context_before", "context_after", "revertible",
            "before_html", "after_html",
        ):
            out[name] = getattr(self, name)
        return out


@dataclass
class ProgressEvent:
    """Событие прогресса/телеметрии; ``data`` несёт прежние ключи события."""

    type: str = ""
    item_id: str | None = None
    data: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "ProgressEvent":
        data = dict(data or {})
        etype = str(data.pop("type", "") or "")
        item_id = data.pop("item_id", None)
        return cls(type=etype, item_id=str(item_id) if item_id is not None else None, data=data)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"type": self.type}
        if self.item_id is not None:
            out["item_id"] = self.item_id
        out.update(self.data)
        return out


@dataclass
class JobConfig:
    """Параметры одного запуска обработки (ранее — dict ``options``)."""

    use_ai: bool = True
    save_mode: str = "library"
    output_format: str = "fb2"     # формат готовой книги: fb2 | epub | azw3
    checkpoint_action: str = "resume"
    proofread_mode: str = "smart"
    batch_size: int = 0            # 0 = авто-предел абзацев; иначе 0…120
    batch_char_budget: int = 0     # 0 = авто по провайдеру; иначе 1000…20000
    max_paragraphs: int = 0        # 0 = авто по провайдеру
    timeout: float = 120.0
    custom_dictionary: list[str] = field(default_factory=list)
    verify_review_edits: bool = True
    ai_arbiter_enabled: bool = True
    concurrency: int = 1
    ai_concurrency: int = 0        # 0 = авто по провайдеру; иначе 0…16
    force_lxml: bool = False
    settings_version: int = 2
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "JobConfig":
        data = dict(data or {})
        known = {f for f in cls.__dataclass_fields__ if f != "extra"}  # type: ignore[attr-defined]
        extra = {k: v for k, v in data.items() if k not in known}
        return cls(extra=extra, **{k: data[k] for k in known if k in data})

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = dict(self.extra)
        for name in self.__dataclass_fields__:
            if name != "extra":
                out[name] = getattr(self, name)
        return out


@dataclass
class CostEstimate:
    """Смета стоимости запуска до старта обработки."""

    cost_usd: float | None = None
    is_local: bool = False
    portions: int | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    provider_id: str = ""
    model: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "CostEstimate":
        data = dict(data or {})
        known = {f for f in cls.__dataclass_fields__ if f != "extra"}  # type: ignore[attr-defined]
        # Прежний формат ответа оценки использует имя batches/portions по-разному.
        if "portions" not in data and "batches" in data:
            data["portions"] = data["batches"]
        extra = {k: v for k, v in data.items() if k not in known}
        return cls(extra=extra, **{k: data[k] for k in known if k in data})

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = dict(self.extra)
        for name in self.__dataclass_fields__:
            if name != "extra":
                out[name] = getattr(self, name)
        return out
