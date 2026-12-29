"""Declarative editorial Profile registry (adapted from Horizon's src/processing/profiles.py).

Each profile lives in `profiles/<id>/` with 4 files:
  - profile.json   : contract (sampling, char budgets, blocks, allowed tools)
  - match.md       : domain routing criteria
  - analysis.md    : Pass-1 0-10 scoring rubric
  - enrichment.md  : Pass-2 structured block writing guidelines
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

logger = logging.getLogger(__name__)

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,48}$")
_ALLOWED_TOOLS = frozenset({"history_search"})
_DEFAULT_PROFILES_DIR = Path(__file__).resolve().parents[2] / "profiles"


class ProfileError(ValueError):
    """Raised when a profile directory or contract fails validation."""


class ProfileBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    title: str
    required: bool = True
    primary: bool = False
    tools: List[str] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def _validate_block_id(cls, v: str) -> str:
        if not _SLUG_RE.match(v):
            raise ValueError(f"Invalid block id: {v!r}")
        return v

    @field_validator("tools")
    @classmethod
    def _validate_tools(cls, v: List[str]) -> List[str]:
        unknown = [t for t in v if t not in _ALLOWED_TOOLS]
        if unknown:
            raise ValueError(f"Unsupported profile block tools: {unknown}")
        return list(dict.fromkeys(v))

    @model_validator(mode="after")
    def _primary_must_be_required(self) -> "ProfileBlock":
        if self.primary and not self.required:
            raise ValueError(f"Primary block '{self.id}' must have required=True")
        return self


class ProfileContract(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    description: str = ""
    sampling: Literal["prefix", "head-middle-tail"] = "prefix"
    analysis_max_chars: int = Field(2500, ge=200, le=60000)
    enrichment_max_chars: int = Field(8000, ge=500, le=64000)
    match_file: str = "match.md"
    analysis_file: str = "analysis.md"
    enrichment_file: str = "enrichment.md"
    blocks: List[ProfileBlock] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def _validate_id(cls, v: str) -> str:
        if not _SLUG_RE.match(v):
            raise ValueError(f"Invalid profile id: {v!r}")
        return v

    @model_validator(mode="after")
    def _validate_blocks(self) -> "ProfileContract":
        seen: set[str] = set()
        primary_count = 0
        for blk in self.blocks:
            if blk.id in seen:
                raise ValueError(f"Duplicate block id '{blk.id}' in profile '{self.id}'")
            seen.add(blk.id)
            if blk.primary:
                primary_count += 1
        if primary_count > 1:
            raise ValueError(f"Profile '{self.id}' defines {primary_count} primary blocks (max 1)")
        return self


class ProfileDefinition(BaseModel):
    """Loaded profile contract plus resolved prompt markdown contents."""

    contract: ProfileContract
    match_prompt: str = ""
    analysis_prompt: str = ""
    enrichment_prompt: str = ""

    @property
    def id(self) -> str:
        return self.contract.id

    @property
    def name(self) -> str:
        return self.contract.name

    @property
    def blocks(self) -> List[ProfileBlock]:
        return self.contract.blocks


def _read_prompt_safe(profile_dir: Path, rel_path: str) -> str:
    """Read a prompt file while strictly blocking path traversal outside profile_dir."""
    root = profile_dir.resolve()
    candidate = (root / rel_path).resolve()
    if not candidate.is_relative_to(root):
        raise ProfileError(f"Prompt path escapes profile directory: {rel_path!r}")
    if not candidate.is_file():
        raise ProfileError(f"Missing prompt file: {candidate}")
    return candidate.read_text(encoding="utf-8").strip()


class ProfileRegistry:
    """Loads, validates, and resolves editorial profiles from disk."""

    def __init__(self, profiles_dir: Optional[Path] = None):
        self.profiles_dir = Path(profiles_dir) if profiles_dir is not None else _DEFAULT_PROFILES_DIR
        self._profiles: Dict[str, ProfileDefinition] = {}
        self._loaded = False

    def load(self) -> "ProfileRegistry":
        self._profiles.clear()
        if not self.profiles_dir.is_dir():
            logger.warning(f"Profiles directory not found: {self.profiles_dir}")
            self._loaded = True
            return self

        for entry in sorted(self.profiles_dir.iterdir()):
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            json_path = entry / "profile.json"
            if not json_path.is_file():
                continue
            try:
                raw = json.loads(json_path.read_text(encoding="utf-8"))
                contract = ProfileContract.model_validate(raw)
                if contract.id != entry.name:
                    raise ProfileError(
                        f"Profile id '{contract.id}' does not match directory '{entry.name}'"
                    )
                if contract.id in self._profiles:
                    raise ProfileError(f"Duplicate profile id: {contract.id}")

                definition = ProfileDefinition(
                    contract=contract,
                    match_prompt=_read_prompt_safe(entry, contract.match_file),
                    analysis_prompt=_read_prompt_safe(entry, contract.analysis_file),
                    enrichment_prompt=_read_prompt_safe(entry, contract.enrichment_file),
                )
                self._profiles[contract.id] = definition
            except Exception as exc:
                raise ProfileError(f"Failed to load profile '{entry.name}': {exc}") from exc

        self._loaded = True
        logger.info(f"已加载 {len(self._profiles)} 个内容 Profile: {list(self._profiles.keys())}")
        return self

    def ensure_loaded(self) -> None:
        if not self._loaded:
            self.load()

    def get(self, profile_id: str) -> Optional[ProfileDefinition]:
        self.ensure_loaded()
        return self._profiles.get(profile_id)

    def list_ids(self) -> List[str]:
        self.ensure_loaded()
        return list(self._profiles.keys())

    def resolve_for_subscription(
        self,
        sub_type: str,
        config: Optional[Dict[str, Any]] = None,
        folo_view_category: Optional[str] = None,
    ) -> Optional[ProfileDefinition]:
        """Resolve editorial profile: explicit config.profile > source-type default mapping."""
        self.ensure_loaded()
        cfg = config or {}
        explicit = str(cfg.get("profile") or "").strip()
        if explicit:
            found = self._profiles.get(explicit)
            if found:
                return found
            logger.warning(f"订阅指定的 profile '{explicit}' 不存在，将使用类型默认映射")

        st = (sub_type or "").lower()
        if st == "digest_pool":
            return self._profiles.get("folo-article") or self._profiles.get("rss-tech")
        if st == "lingowhale" or (st == "news" and cfg.get("source") == "lingowhale_daily"):
            return self._profiles.get("lingowhale")
        if st == "news":
            return self._profiles.get("zhihu")
        if st == "rss":
            return self._profiles.get("rss-tech")
        if st == "folo":
            if folo_view_category in ("social", "notification"):
                return self._profiles.get("folo-social") or self._profiles.get("folo-article")
            return self._profiles.get("folo-article")
        return None


profile_registry = ProfileRegistry()
