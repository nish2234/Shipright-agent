"""Load, validate and compile tenant policy (docs/RULES.md §8, §13).

Validation is strict and runs at startup: unknown conditions, bad params, duplicate ids, rules for
non-allowed tools, or a `source` that doesn't resolve to a real `## ` heading all fail loudly.

CLI:  python -m agent.policy.loader [tenants_dir]
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from ..config import get_settings
from .conditions import CONDITIONS
from .schema import CarrierConfig, RuleSpec, TenantConfig, ToolRules


class PolicyError(Exception):
    def __init__(self, errors: list[str]):
        super().__init__("\n".join(errors))
        self.errors = errors


@dataclass(frozen=True)
class CompiledRule:
    rule_id: str                         # <scope>.<tool>.<id>
    kind: str                            # block | require_approval
    conditions: tuple[tuple[str, Any], ...]  # (condition name, normalized param) — AND
    source: str


@dataclass(frozen=True)
class TenantPolicy:
    config: TenantConfig
    rules: dict[tuple[str, str], tuple[CompiledRule, ...]] = field(default_factory=dict)

    @property
    def tenant_id(self) -> str:
        return self.config.tenant_id

    def intent_enabled(self, intent: str) -> bool:
        return intent in self.config.intents

    def tool_allowed(self, intent: str, tool: str) -> bool:
        spec = self.config.intents.get(intent)  # type: ignore[call-overload]
        return spec is not None and tool in spec.allowed_tools

    def rules_for(self, intent: str, tool: str) -> tuple[CompiledRule, ...]:
        """tool_defaults first, then intent-specific (RULES.md §9)."""
        return self.rules.get(("defaults", tool), ()) + self.rules.get((intent, tool), ())

    @property
    def refund_lookback_days(self) -> int:
        days = [p[0] for rs in self.rules.values() for r in rs for n, p in r.conditions
                if n == "refunds_in_days"]
        return max(days, default=365)


# ---------- helpers ----------

def slug(heading: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", heading.lower()).strip("-")


def doc_headings(doc: Path) -> set[str]:
    return {slug(line[3:].strip()) for line in doc.read_text().splitlines() if line.startswith("## ")}


def resolve_source(tenants_dir: Path, tenant_id: str, source: str) -> tuple[Path, str]:
    doc, _, section = source.partition("#")
    if doc.startswith("_shared/"):
        return tenants_dir / "_shared" / "kb" / f"{doc.removeprefix('_shared/')}.md", section
    return tenants_dir / tenant_id / "kb" / f"{doc}.md", section


def _source_error(tenants_dir: Path, tenant_id: str, source: str) -> str | None:
    doc, section = resolve_source(tenants_dir, tenant_id, source)
    if not doc.is_file():
        return f"source document not found: {doc.relative_to(tenants_dir)}"
    if section not in doc_headings(doc):
        return f"section '#{section}' not found in {doc.relative_to(tenants_dir)}"
    return None


def _fmt_validation(prefix: str, e: ValidationError) -> list[str]:
    return [f"{prefix}: {'.'.join(str(x) for x in err['loc'])}: {err['msg']}" for err in e.errors()]


# ---------- compile ----------

def _compile_rule(scope: str, tool: str, kind: str, spec: RuleSpec, tenants_dir: Path,
                  tenant_id: str, errors: list[str]) -> CompiledRule | None:
    rule_id = f"{scope}.{tool}.{spec.id}"
    conds: list[tuple[str, Any]] = []
    for name, param in spec.if_.items():
        cond = CONDITIONS.get(name)
        if cond is None:
            errors.append(f"{tenant_id}: {rule_id}: unknown condition '{name}'")
            continue
        try:
            conds.append((name, cond.validate(param)))
        except ValueError as e:
            errors.append(f"{tenant_id}: {rule_id}: condition '{name}' {e}")
    if (err := _source_error(tenants_dir, tenant_id, spec.source)) is not None:
        errors.append(f"{tenant_id}: {rule_id}: {err}")
    if len(conds) != len(spec.if_):
        return None
    return CompiledRule(rule_id, kind, tuple(conds), spec.source)


def _compile_ruleset(scope: str, tool: str, ruleset: ToolRules, tenants_dir: Path, tenant_id: str,
                     errors: list[str]) -> tuple[CompiledRule, ...]:
    out = []
    for kind, specs in (("block", ruleset.block), ("require_approval", ruleset.require_approval)):
        for spec in specs:
            rule = _compile_rule(scope, tool, kind, spec, tenants_dir, tenant_id, errors)
            if rule:
                out.append(rule)
    return tuple(out)


def compile_tenant(tenants_dir: Path, tenant_id: str) -> TenantPolicy:
    path = tenants_dir / tenant_id / "tenant.yaml"
    if tenant_id.startswith("_") or not path.is_file():
        raise KeyError(tenant_id)
    try:
        cfg = TenantConfig.model_validate(yaml.safe_load(path.read_text()))
    except ValidationError as e:
        raise PolicyError(_fmt_validation(tenant_id, e)) from e

    errors: list[str] = []
    if cfg.tenant_id != tenant_id:
        errors.append(f"{tenant_id}: tenant_id '{cfg.tenant_id}' does not match folder name")

    rules: dict[tuple[str, str], tuple[CompiledRule, ...]] = {}
    for tool, ruleset in cfg.tool_defaults.items():
        rules[("defaults", tool)] = _compile_ruleset("defaults", tool, ruleset, tenants_dir,
                                                     tenant_id, errors)
    for intent, spec in cfg.intents.items():
        for tool, ruleset in spec.rules.items():
            rules[(intent, tool)] = _compile_ruleset(intent, tool, ruleset, tenants_dir,
                                                     tenant_id, errors)
    if errors:
        raise PolicyError(errors)
    return TenantPolicy(cfg, rules)


def compile_carriers(tenants_dir: Path) -> dict[str, CarrierConfig]:
    raw = yaml.safe_load((tenants_dir / "_shared" / "carriers.yaml").read_text())
    errors: list[str] = []
    carriers: dict[str, CarrierConfig] = {}
    for name, data in (raw or {}).get("carriers", {}).items():
        try:
            c = CarrierConfig.model_validate(data)
        except ValidationError as e:
            errors += _fmt_validation(f"carriers.{name}", e)
            continue
        if (err := _source_error(tenants_dir, "_shared", c.source)) is not None:
            errors.append(f"carriers.{name}: {err}")
        carriers[name] = c
    if errors:
        raise PolicyError(errors)
    return carriers


# ---------- public API (cached against settings.tenants_dir) ----------

def tenants_dir() -> Path:
    return Path(get_settings().tenants_dir)


def tenant_ids(root: Path | None = None) -> list[str]:
    root = root or tenants_dir()
    return sorted(p.name for p in root.iterdir()
                  if p.is_dir() and not p.name.startswith("_") and (p / "tenant.yaml").is_file())


@lru_cache
def load_policy(tenant_id: str) -> TenantPolicy:
    return compile_tenant(tenants_dir(), tenant_id)


@lru_cache
def load_carriers() -> dict[str, CarrierConfig]:
    return compile_carriers(tenants_dir())


def load_tenant(tenant_id: str) -> TenantConfig:
    return load_policy(tenant_id).config


def list_tenants() -> list[dict[str, str]]:
    return [{"tenant_id": t, "display_name": load_tenant(t).display_name} for t in tenant_ids()]


def validate_all(root: Path | None = None) -> list[str]:
    """Every error across all tenants + carriers (empty list = valid)."""
    root = root or tenants_dir()
    errors: list[str] = []
    for t in tenant_ids(root):
        try:
            compile_tenant(root, t)
        except PolicyError as e:
            errors += e.errors
    try:
        compile_carriers(root)
    except PolicyError as e:
        errors += e.errors
    return errors


def main(argv: list[str]) -> int:
    root = Path(argv[1]) if len(argv) > 1 else tenants_dir()
    errors = validate_all(root)
    for t in tenant_ids(root):
        failed = any(e.startswith(f"{t}:") for e in errors)
        print(f"{'ERR' if failed else 'ok '} {t}")
    for e in errors:
        print(f"  - {e}")
    print(f"{len(errors)} error(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
