"""下载规则：捕捉到资源时按站点 / 类型 / 大小 / 关键词自动下载或提醒。"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from .config import app_data_dir

logger = logging.getLogger(__name__)

RULE_KIND_LABEL = {"": "任意", "video": "视频", "audio": "音频", "image": "图片"}
RULE_ACTION_LABEL = {"auto": "自动下载", "notify": "仅提醒"}


@dataclass
class Rule:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    name: str = ""
    enabled: bool = True
    kind: str = ""                 # video / audio / image / 空表示任意
    pattern: str = ""              # 资源地址关键词，留空表示任意
    min_size: int = 0              # 最小字节数，0 表示不限
    action: str = "auto"           # auto 自动下载 / notify 仅提醒

    def matches(self, url: str, kind: str, size: int) -> bool:
        if not self.enabled:
            return False
        if self.kind and self.kind != kind:
            return False
        if self.min_size and size < self.min_size:
            return False
        pattern = (self.pattern or "").strip().lower()
        if not pattern:
            return True
        return pattern in (url or "").lower()


class RuleStore:
    """规则的读写与匹配，保存在 rules.json。"""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (app_data_dir() / "rules.json")
        self._rules: list[Rule] = self._load()

    def _load(self) -> list[Rule]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except Exception:
            logger.exception("读取下载规则失败")
            return []
        if not isinstance(data, list):
            return []
        known = {item.name for item in fields(Rule)}
        result: list[Rule] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            try:
                result.append(Rule(**{key: value for key, value in item.items() if key in known}))
            except Exception:
                logger.exception("规则条目无效：%s", item)
        return result

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_name(self.path.name + ".tmp")
            temp.write_text(
                json.dumps([asdict(rule) for rule in self._rules], ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            temp.replace(self.path)
        except Exception:
            logger.exception("保存下载规则失败")

    def rules(self) -> list[Rule]:
        return list(self._rules)

    def add(self, rule: Rule) -> None:
        self._rules.append(rule)
        self._save()

    def remove(self, rule_id: str) -> None:
        self._rules = [rule for rule in self._rules if rule.id != rule_id]
        self._save()

    def set_enabled(self, rule_id: str, enabled: bool) -> None:
        for rule in self._rules:
            if rule.id == rule_id:
                rule.enabled = enabled
        self._save()

    def move(self, rule_id: str, delta: int) -> None:
        for index, rule in enumerate(self._rules):
            if rule.id != rule_id:
                continue
            target = max(0, min(len(self._rules) - 1, index + delta))
            if target == index:
                return
            self._rules.insert(target, self._rules.pop(index))
            self._save()
            return

    def match(self, url: str, kind: str, size: int) -> Rule | None:
        """返回第一条命中的规则，顺序即优先级。"""
        for rule in self._rules:
            if rule.matches(url, kind, size):
                return rule
        return None
