"""Configuration loading from .dbt-plan.yml and environment variables.

Precedence (highest wins): CLI flags > env vars > config file > defaults.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

# pyyaml is not a dependency — use a simple parser for the minimal config format
# This avoids adding runtime dependencies per project rules


class ConfigError(ValueError):
    """A configuration cannot be used without changing the intended policy."""


DEFAULT_DIALECT = "snowflake"
FAIL_ON_CHOICES = ("destructive", "warning", "never")
OUTPUT_FORMATS = ("text", "github", "json")

# dbt adapter names are mostly sqlglot dialect names already, so only the ones
# that genuinely differ are listed. Anything sqlglot does not know falls back to
# the default rather than raising -- vertica and firebolt have no dialect, and a
# project using them should still get a report.
_ADAPTER_ALIASES = {
    "sqlserver": "tsql",
    "synapse": "tsql",
    "glue": "spark",
    "spark_session": "spark",
}


def sqlglot_dialect_for_adapter(adapter_type: str | None) -> str | None:
    """The sqlglot dialect matching a dbt adapter, or None if there is not one."""
    name = (adapter_type or "").strip().lower()
    if not name:
        return None
    name = _ADAPTER_ALIASES.get(name, name)

    from sqlglot.dialects import Dialects

    return name if name in {d.value for d in Dialects} else None


@dataclass
class Config:
    """Resolved dbt-plan configuration."""

    ignore_models: list[str] = field(default_factory=list)
    # Models whose destructive change has been reviewed and accepted. Unlike
    # ignore_models these are still reported in full; they just stop driving
    # the exit code. Named models only -- there is deliberately no "all".
    acknowledge_models: list[str] = field(default_factory=list)
    warning_exit_code: int = 2
    # Cascade impacts printed per model in text/github output. 0 means no
    # limit -- print every impact. JSON always carries all of them.
    max_cascade_lines: int = field(default=10, kw_only=True)
    fail_on: str | None = None
    format: str = "text"
    no_color: bool = False
    verbose: bool = False
    dialect: str = DEFAULT_DIALECT
    # Whether a human chose that dialect. "snowflake" is both the fallback and a
    # real answer, so without this the manifest could never override the default.
    dialect_explicit: bool = False
    compile_command: str = (
        "dbt compile"  # command to compile dbt project (e.g., "uv run dbt compile")
    )

    def resolve_dialect(self, adapter_type: str | None) -> str:
        """The dialect to parse with, once the project itself has had its say.

        Precedence matches everything else here -- CLI, env, file, project,
        default -- and `self.dialect` already carries the env and file layers.
        The manifest's `adapter_type` only speaks when no human did, which is why
        a BigQuery project used to be parsed as Snowflake with no flags passed.
        """
        if self.dialect_explicit:
            return self.dialect
        return sqlglot_dialect_for_adapter(adapter_type) or self.dialect

    @classmethod
    def load(cls, project_dir: str | Path = ".", *, fail_on: str | None = None) -> Config:
        """Load file/env policy, apply the CLI override, then validate the result."""
        config = cls()
        config._load_file(Path(project_dir))
        config._load_env()
        if fail_on is not None:
            config.fail_on = fail_on
        if config.fail_on is not None and config.fail_on not in FAIL_ON_CHOICES:
            raise ConfigError(
                f"Invalid fail_on={config.fail_on!r}; choose destructive, warning, or never"
            )
        if config.warning_exit_code == 3:
            raise ConfigError(
                "warning_exit_code=3 is reserved for execution errors; choose 0 or 2"
            )
        return config

    def _load_file(self, project_dir: Path) -> None:
        """Load .dbt-plan.yml if it exists. Simple key: value parser."""
        config_path = project_dir / ".dbt-plan.yml"
        try:
            text = config_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            if isinstance(exc, FileNotFoundError) and not config_path.is_symlink():
                return
            raise ConfigError(f"Could not read configuration {config_path}: {exc}") from exc

        # Strip BOM that some editors prepend to UTF-8 files
        lines = [
            self._strip_inline_comment(line).rstrip()
            for line in text.lstrip("\ufeff").splitlines()
        ]
        root_indent = min((len(line) - len(line.lstrip()) for line in lines if line), default=0)
        list_keys = {"ignore_models", "acknowledge_models"}
        policy_keys = list_keys | {"fail_on", "warning_exit_code"}
        policy_lines: dict[str, int] = {}
        known_keys = policy_keys | {
            "format",
            "no_color",
            "verbose",
            "dialect",
            "include_packages",
            "compile_command",
            "max_cascade_lines",
        }

        line_number = 0
        while line_number < len(lines):
            raw_line = lines[line_number]
            line_number += 1
            stripped_line = raw_line.strip()
            if not stripped_line:
                continue
            if len(raw_line) - len(raw_line.lstrip()) != root_indent:
                self._warn_config(project_dir, line_number, "cannot understand nested setting")
                continue

            if ":" not in stripped_line:
                self._warn_config(project_dir, line_number, "cannot understand setting")
                continue

            key, _, value = stripped_line.partition(":")
            key = key.strip()
            value = value.strip()

            if not key:
                self._warn_config(project_dir, line_number, "cannot understand setting")
                continue

            if key not in known_keys:
                self._warn_config(project_dir, line_number, f"cannot understand {key}")
                continue

            if key in policy_keys:
                if key in policy_lines:
                    raise ConfigError(
                        f"{config_path}:{line_number}: duplicate policy setting {key!r} "
                        f"(first defined on line {policy_lines[key]})"
                    )
                policy_lines[key] = line_number

            if key in list_keys and not value:
                values = []
                item_indent = None
                while line_number < len(lines):
                    list_line = lines[line_number]
                    list_content = list_line.strip()
                    if not list_content:
                        line_number += 1
                        continue
                    list_indent = len(list_line) - len(list_line.lstrip())
                    if list_indent <= root_indent:
                        break
                    line_number += 1
                    if item_indent is None:
                        item_indent = list_indent
                    marker, *item = list_content.split(maxsplit=1)
                    if list_indent != item_indent or marker != "-":
                        self._warn_config(
                            project_dir,
                            line_number,
                            f"cannot understand {key} list item",
                        )
                        continue
                    if item:
                        values.append(self._unquote_scalar(item[0]))
                setattr(self, key, values)
                continue

            if key in list_keys:
                # Parse bracket list: [model1, model2] or comma-separated
                parsed = self._parse_inline_list(value)
                if parsed is None:
                    self._warn_config(project_dir, line_number, f"cannot understand {key}")
                else:
                    setattr(self, key, parsed)
                continue

            value = self._unquote_scalar(value)
            if key == "fail_on":
                # Validate after overrides, just like reserved warning_exit_code.
                self.fail_on = value
            elif key == "warning_exit_code":
                try:
                    val = int(value)
                    if 0 <= val <= 255:
                        self.warning_exit_code = val
                    else:
                        self._warn_config(project_dir, line_number, f"cannot understand {key}")
                except ValueError:
                    self._warn_config(project_dir, line_number, f"cannot understand {key}")
            elif key == "max_cascade_lines":
                try:
                    val = int(value)
                    if val >= 0:
                        self.max_cascade_lines = val
                    else:
                        self._warn_config(project_dir, line_number, f"cannot understand {key}")
                except ValueError:
                    self._warn_config(project_dir, line_number, f"cannot understand {key}")
            elif key == "format":
                if value in OUTPUT_FORMATS:
                    self.format = value
                else:
                    self._warn_config(project_dir, line_number, f"cannot understand {key}")
            elif key == "no_color":
                if value.lower() in ("true", "1", "yes"):
                    self.no_color = True
                elif value.lower() in ("false", "0", "no"):
                    self.no_color = False
                else:
                    self._warn_config(project_dir, line_number, f"cannot understand {key}")
            elif key == "verbose":
                if value.lower() in ("true", "1", "yes"):
                    self.verbose = True
                elif value.lower() in ("false", "0", "no"):
                    self.verbose = False
                else:
                    self._warn_config(project_dir, line_number, f"cannot understand {key}")
            elif key == "dialect":
                # Only allow alphanumeric dialect names (sqlglot dialect identifiers)
                if value.isalnum():
                    self.dialect = self._unquote_scalar(value)
                    self.dialect_explicit = True
                else:
                    self._warn_config(project_dir, line_number, f"cannot understand {key}")
            elif key == "include_packages":
                # Still recognised so it can be told apart from a typo, but it no
                # longer does anything. It only ever widened the manifest index,
                # while the compiled scan covers the root project alone -- so the
                # models it added were never examined, and the uncompiled-model
                # check then reported them as a broken compile. See the removal
                # note in CHANGELOG 0.11.0.
                self._warn_config(
                    project_dir,
                    line_number,
                    "include_packages is ignored; it never checked package models "
                    "and reported a healthy compile as incomplete",
                )
            elif key == "compile_command":
                if value:
                    self.compile_command = value
                else:
                    self._warn_config(project_dir, line_number, f"cannot understand {key}")

    @staticmethod
    def _strip_inline_comment(value: str) -> str:
        quote = None
        for index, char in enumerate(value):
            if char in ("'", '"'):
                if quote == char:
                    quote = None
                elif quote is None:
                    quote = char
            elif char == "#" and quote is None and (index == 0 or value[index - 1].isspace()):
                return value[:index]
        return value

    @staticmethod
    def _unquote_scalar(value: str) -> str:
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            return value[1:-1]
        return value

    @classmethod
    def _parse_inline_list(cls, value: str) -> list[str] | None:
        if value.startswith("[") != value.endswith("]"):
            return None
        if value.startswith("["):
            value = value[1:-1].strip()
        items = []
        quote = None
        start = 0
        for index, char in enumerate(value):
            if char in ("'", '"'):
                if char == quote:
                    quote = None
                elif quote is None:
                    quote = char
            elif char == "," and quote is None:
                items.append(value[start:index])
                start = index + 1
            elif char in "[]{}" and quote is None:
                return None
        if quote is not None:
            return None
        items.append(value[start:])
        return [cls._unquote_scalar(item.strip()) for item in items if item.strip()]

    @staticmethod
    def _warn_config(project_dir: Path, line_number: int, message: str) -> None:
        print(
            f"{project_dir / '.dbt-plan.yml'}:{line_number}: warning: {message}",
            file=sys.stderr,
        )

    def _load_env(self) -> None:
        """Override config with environment variables."""
        if "DBT_PLAN_FAIL_ON" in os.environ:
            self.fail_on = os.environ["DBT_PLAN_FAIL_ON"]
        if fmt := os.environ.get("DBT_PLAN_FORMAT"):
            if fmt in OUTPUT_FORMATS:
                self.format = fmt
            else:
                # Same warning the config file gives for a bad format, so a
                # typo in CI is visible instead of silently falling back.
                print(
                    "warning: ignoring invalid DBT_PLAN_FORMAT="
                    f"{fmt!r}; choose {', '.join(OUTPUT_FORMATS)}",
                    file=sys.stderr,
                )
        if os.environ.get("DBT_PLAN_NO_COLOR", "").lower() in ("true", "1", "yes"):
            self.no_color = True
        if os.environ.get("DBT_PLAN_VERBOSE", "").lower() in ("true", "1", "yes"):
            self.verbose = True
        if dialect := os.environ.get("DBT_PLAN_DIALECT"):
            if dialect.isalnum():
                self.dialect = dialect
                self.dialect_explicit = True
        if (ignore := os.environ.get("DBT_PLAN_IGNORE_MODELS")) is not None:
            self.ignore_models = [m.strip() for m in ignore.split(",") if m.strip()]
        if (ack := os.environ.get("DBT_PLAN_ACKNOWLEDGE")) is not None:
            self.acknowledge_models = [m.strip() for m in ack.split(",") if m.strip()]
        if wec := os.environ.get("DBT_PLAN_WARNING_EXIT_CODE"):
            try:
                val = int(wec)
            except ValueError:
                val = None
            if val is not None and 0 <= val <= 255:
                self.warning_exit_code = val
            else:
                print(
                    f"warning: ignoring invalid DBT_PLAN_WARNING_EXIT_CODE={wec!r}; "
                    "expected an integer from 0 to 255",
                    file=sys.stderr,
                )
        if mcl := os.environ.get("DBT_PLAN_MAX_CASCADE_LINES"):
            try:
                val = int(mcl)
                if val >= 0:
                    self.max_cascade_lines = val
            except ValueError:
                pass
        if cc := os.environ.get("DBT_PLAN_COMPILE_COMMAND"):
            if cc:
                self.compile_command = cc
