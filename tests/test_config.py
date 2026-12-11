"""Tests for configuration loading from .dbt-plan.yml and env vars."""

import pytest

from dbt_plan.config import Config, ConfigError


class TestConfigDefaults:
    def test_default_values(self, tmp_path):
        """Config without file or env vars returns defaults."""
        config = Config.load(tmp_path)
        assert config.ignore_models == []
        assert config.warning_exit_code == 2
        assert config.max_cascade_lines == 10
        assert config.format == "text"
        assert config.no_color is False
        assert config.verbose is False
        assert config.dialect == "snowflake"

    def test_constructor_preserves_positional_policy_options(self):
        config = Config([], [], 2, "destructive", "json")
        assert (config.fail_on, config.format) == ("destructive", "json")


class TestConfigFile:
    def test_load_ignore_models(self, tmp_path):
        """Parses ignore_models list from config file."""
        (tmp_path / ".dbt-plan.yml").write_text("ignore_models: [test_model, staging_temp]\n")
        config = Config.load(tmp_path)
        assert config.ignore_models == ["test_model", "staging_temp"]

    def test_load_warning_exit_code(self, tmp_path):
        """Parses warning_exit_code as integer."""
        (tmp_path / ".dbt-plan.yml").write_text("warning_exit_code: 0\n")
        config = Config.load(tmp_path)
        assert config.warning_exit_code == 0

    def test_load_max_cascade_lines(self, tmp_path):
        """Parses max_cascade_lines as integer."""
        (tmp_path / ".dbt-plan.yml").write_text("max_cascade_lines: 3\n")
        config = Config.load(tmp_path)
        assert config.max_cascade_lines == 3

    def test_load_max_cascade_lines_zero_means_no_limit(self, tmp_path):
        """0 means print every cascade impact, not none of them."""
        (tmp_path / ".dbt-plan.yml").write_text("max_cascade_lines: 0\n")
        config = Config.load(tmp_path)
        assert config.max_cascade_lines == 0

    def test_max_cascade_lines_rejects_negative(self, tmp_path, capsys):
        """A negative cap is not a setting; the default stands."""
        (tmp_path / ".dbt-plan.yml").write_text("max_cascade_lines: -1\n")
        config = Config.load(tmp_path)
        assert config.max_cascade_lines == 10  # default
        assert ":1: warning: cannot understand max_cascade_lines" in capsys.readouterr().err

    def test_file_max_cascade_lines_non_numeric(self, tmp_path, capsys):
        """Non-numeric max_cascade_lines in config file is ignored."""
        (tmp_path / ".dbt-plan.yml").write_text("max_cascade_lines: abc\n")
        config = Config.load(tmp_path)
        assert config.max_cascade_lines == 10  # default
        assert ":1: warning: cannot understand max_cascade_lines" in capsys.readouterr().err

    def test_load_format(self, tmp_path):
        """Parses format option."""
        (tmp_path / ".dbt-plan.yml").write_text("format: github\n")
        config = Config.load(tmp_path)
        assert config.format == "github"

    def test_load_dialect(self, tmp_path):
        """Parses dialect option."""
        (tmp_path / ".dbt-plan.yml").write_text("dialect: bigquery\n")
        config = Config.load(tmp_path)
        assert config.dialect == "bigquery"

    def test_load_quoted_scalar(self, tmp_path):
        (tmp_path / ".dbt-plan.yml").write_text('dialect: "bigquery"\n')
        assert Config.load(tmp_path).dialect == "bigquery"

    def test_load_trailing_comment(self, tmp_path):
        (tmp_path / ".dbt-plan.yml").write_text("dialect: bigquery  # warehouse\n")
        assert Config.load(tmp_path).dialect == "bigquery"

    def test_hash_inside_quoted_scalar_is_not_a_comment(self, tmp_path):
        (tmp_path / ".dbt-plan.yml").write_text('compile_command: "dbt # compile"\n')
        assert Config.load(tmp_path).compile_command == "dbt # compile"

    def test_load_block_lists(self, tmp_path):
        (tmp_path / ".dbt-plan.yml").write_text(
            "ignore_models:\n"
            "  - staging_a\n"
            "  - 'staging_b' # comment\n"
            "acknowledge_models:\n"
            '  - "accepted_model"\n'
        )
        config = Config.load(tmp_path)
        assert config.ignore_models == ["staging_a", "staging_b"]
        assert config.acknowledge_models == ["accepted_model"]

    def test_inline_lists_keep_quoted_commas_and_comments(self, tmp_path):
        (tmp_path / ".dbt-plan.yml").write_text(
            'ignore_models: ["archive # note,orders,cache"] # one name\n'
            "acknowledge_models: 'orders', \"next\" # two items\n",
            encoding="utf-8",
        )
        config = Config.load(tmp_path)
        assert config.ignore_models == ["archive # note,orders,cache"]
        assert config.acknowledge_models == ["orders", "next"]

    @pytest.mark.parametrize("value", ["[[stage, orders, cache]]", "[{stage, orders, cache}]"])
    def test_inline_lists_refuse_nested_collections(self, tmp_path, capsys, value):
        (tmp_path / ".dbt-plan.yml").write_text(f"ignore_models: {value}\n", encoding="utf-8")
        assert Config.load(tmp_path).ignore_models == []
        assert ":1: warning: cannot understand ignore_models" in capsys.readouterr().err

    def test_nested_policy_does_not_become_a_top_level_key(self, tmp_path, capsys):
        (tmp_path / ".dbt-plan.yml").write_text(
            "# Indented file\n"
            "    format: json\n"
            "    ignore_models:\n"
            "      - catalog\n"
            "    policy:\n"
            "      fail_on: never\n",
            encoding="utf-8",
        )
        config = Config.load(tmp_path)
        assert config.format == "json" and config.ignore_models == ["catalog"]
        assert config.fail_on is None
        assert ":6: warning:" in capsys.readouterr().err

    def test_malformed_block_list_items_do_not_enable_a_waiver(self, tmp_path, capsys):
        (tmp_path / ".dbt-plan.yml").write_text(
            "ignore_models:\n  -orders\n  - 'catalog'\n    - customers\n",
            encoding="utf-8",
        )
        assert Config.load(tmp_path).ignore_models == ["catalog"]
        warning = capsys.readouterr().err
        assert ":2: warning:" in warning and ":4: warning:" in warning

    @pytest.mark.parametrize(
        ("setting", "first", "second"),
        [
            ("fail_on", "warning", "never"),
            ("warning_exit_code", "2", "0"),
            ("ignore_models", "[]", "[orders]"),
            ("acknowledge_models", "[]", "[orders]"),
        ],
    )
    def test_duplicate_policy_key_is_an_error(self, tmp_path, setting, first, second):
        (tmp_path / ".dbt-plan.yml").write_text(
            f"{setting}: {first}\n# policy\n{setting}: {second}\n", encoding="utf-8"
        )
        with pytest.raises(ConfigError, match=rf"\.dbt-plan\.yml:3:.*{setting}.*line 1"):
            Config.load(tmp_path)

    def test_malformed_setting_warns_with_line_number(self, tmp_path, capsys):
        (tmp_path / ".dbt-plan.yml").write_text("format: xml\n")
        config = Config.load(tmp_path)
        assert config.format == "text"
        warning = capsys.readouterr().err
        assert ":1: warning: cannot understand format" in warning

    def test_unknown_key_warns_with_line_number_and_keeps_parsing(self, tmp_path, capsys):
        (tmp_path / ".dbt-plan.yml").write_text("dialects: bigquery\nformat: json\n")
        config = Config.load(tmp_path)
        assert config.dialect == "snowflake"
        assert config.format == "json"
        assert ":1: warning: cannot understand dialects" in capsys.readouterr().err

    def test_ignores_comments_and_blanks(self, tmp_path):
        """Comments and blank lines are skipped."""
        (tmp_path / ".dbt-plan.yml").write_text(
            "# This is a comment\n\nwarning_exit_code: 0\n# Another comment\n"
        )
        config = Config.load(tmp_path)
        assert config.warning_exit_code == 0

    def test_invalid_format_ignored(self, tmp_path):
        """Invalid format value is ignored, keeps default."""
        (tmp_path / ".dbt-plan.yml").write_text("format: xml\n")
        config = Config.load(tmp_path)
        assert config.format == "text"

    def test_malicious_dialect_rejected(self, tmp_path):
        """Non-alphanumeric dialect values are rejected."""
        (tmp_path / ".dbt-plan.yml").write_text("dialect: ; rm -rf /\n")
        config = Config.load(tmp_path)
        assert config.dialect == "snowflake"  # stays default

    def test_malicious_dialect_does_not_suppress_manifest_inference(self, tmp_path, capsys):
        """A rejected dialect value must not block manifest adapter inference."""
        (tmp_path / ".dbt-plan.yml").write_text("dialect: ; rm -rf /\n")
        config = Config.load(tmp_path)
        assert config.dialect_explicit is False
        assert config.resolve_dialect("bigquery") == "bigquery"
        assert ":1: warning: cannot understand dialect" in capsys.readouterr().err

    def test_file_dialect_sets_explicit(self, tmp_path):
        """A valid dialect value is treated as an explicit human choice."""
        (tmp_path / ".dbt-plan.yml").write_text("dialect: bigquery\n")
        config = Config.load(tmp_path)
        assert config.dialect_explicit is True
        assert config.resolve_dialect("duckdb") == "bigquery"

    def test_missing_file_uses_defaults(self, tmp_path):
        """No config file → all defaults."""
        config = Config.load(tmp_path)
        assert config.dialect == "snowflake"

    def test_format_config_value(self, tmp_path):
        """Config format value is loaded correctly."""
        (tmp_path / ".dbt-plan.yml").write_text("format: github\n")
        config = Config.load(tmp_path)
        assert config.format == "github"

    def test_invalid_format_markdown_ignored(self, tmp_path):
        """Invalid format 'markdown' uses default text."""
        (tmp_path / ".dbt-plan.yml").write_text("format: markdown\n")
        config = Config.load(tmp_path)
        assert config.format == "text"


class TestEnvVars:
    def test_env_overrides_format(self, tmp_path, monkeypatch):
        """DBT_PLAN_FORMAT env var overrides config file."""
        (tmp_path / ".dbt-plan.yml").write_text("format: text\n")
        monkeypatch.setenv("DBT_PLAN_FORMAT", "json")
        config = Config.load(tmp_path)
        assert config.format == "json"

    def test_env_invalid_format_warns_and_falls_back(self, tmp_path, monkeypatch, capsys):
        """An invalid DBT_PLAN_FORMAT warns and falls back to the file format."""
        (tmp_path / ".dbt-plan.yml").write_text("format: github\n")
        monkeypatch.setenv("DBT_PLAN_FORMAT", "jsno")
        config = Config.load(tmp_path)
        assert config.format == "github"
        warning = capsys.readouterr().err
        assert "DBT_PLAN_FORMAT" in warning
        assert "'jsno'" in warning
        assert "text, github, json" in warning

    def test_env_valid_format_is_silent(self, tmp_path, monkeypatch, capsys):
        """A valid DBT_PLAN_FORMAT applies with no warning."""
        (tmp_path / ".dbt-plan.yml").write_text("format: text\n")
        monkeypatch.setenv("DBT_PLAN_FORMAT", "json")
        config = Config.load(tmp_path)
        assert config.format == "json"
        assert capsys.readouterr().err == ""

    def test_env_format_unset_is_silent(self, tmp_path, monkeypatch, capsys):
        """No DBT_PLAN_FORMAT keeps the file format with no warning."""
        (tmp_path / ".dbt-plan.yml").write_text("format: github\n")
        monkeypatch.delenv("DBT_PLAN_FORMAT", raising=False)
        config = Config.load(tmp_path)
        assert config.format == "github"
        assert capsys.readouterr().err == ""

    def test_env_no_color(self, tmp_path, monkeypatch):
        """DBT_PLAN_NO_COLOR=true enables no_color."""
        monkeypatch.setenv("DBT_PLAN_NO_COLOR", "true")
        config = Config.load(tmp_path)
        assert config.no_color is True

    def test_env_verbose(self, tmp_path, monkeypatch):
        """DBT_PLAN_VERBOSE=1 enables verbose."""
        monkeypatch.setenv("DBT_PLAN_VERBOSE", "1")
        config = Config.load(tmp_path)
        assert config.verbose is True

    def test_env_dialect(self, tmp_path, monkeypatch):
        """DBT_PLAN_DIALECT overrides config."""
        (tmp_path / ".dbt-plan.yml").write_text("dialect: snowflake\n")
        monkeypatch.setenv("DBT_PLAN_DIALECT", "postgres")
        config = Config.load(tmp_path)
        assert config.dialect == "postgres"

    def test_env_ignore_models(self, tmp_path, monkeypatch):
        """DBT_PLAN_IGNORE_MODELS as comma-separated list."""
        monkeypatch.setenv("DBT_PLAN_IGNORE_MODELS", "model_a, model_b")
        config = Config.load(tmp_path)
        assert config.ignore_models == ["model_a", "model_b"]

    def test_empty_environment_ignore_list_replaces_file_list(self, tmp_path, monkeypatch):
        (tmp_path / ".dbt-plan.yml").write_text("ignore_models: [catalog]\n", encoding="utf-8")
        monkeypatch.setenv("DBT_PLAN_IGNORE_MODELS", "")
        assert Config.load(tmp_path).ignore_models == []

    def test_env_warning_exit_code(self, tmp_path, monkeypatch, capsys):
        """DBT_PLAN_WARNING_EXIT_CODE overrides config without warning."""
        (tmp_path / ".dbt-plan.yml").write_text("warning_exit_code: 0\n")
        monkeypatch.setenv("DBT_PLAN_WARNING_EXIT_CODE", "2")
        config = Config.load(tmp_path)
        assert config.warning_exit_code == 2
        assert capsys.readouterr().err == ""

    def test_env_max_cascade_lines(self, tmp_path, monkeypatch):
        """DBT_PLAN_MAX_CASCADE_LINES overrides config."""
        (tmp_path / ".dbt-plan.yml").write_text("max_cascade_lines: 3\n")
        monkeypatch.setenv("DBT_PLAN_MAX_CASCADE_LINES", "5")
        config = Config.load(tmp_path)
        assert config.max_cascade_lines == 5

    def test_env_max_cascade_lines_zero(self, tmp_path, monkeypatch):
        """DBT_PLAN_MAX_CASCADE_LINES=0 means no limit."""
        monkeypatch.setenv("DBT_PLAN_MAX_CASCADE_LINES", "0")
        config = Config.load(tmp_path)
        assert config.max_cascade_lines == 0

    def test_env_max_cascade_lines_rejects_negative(self, tmp_path, monkeypatch):
        """Env var with a negative cap is ignored."""
        monkeypatch.setenv("DBT_PLAN_MAX_CASCADE_LINES", "-5")
        config = Config.load(tmp_path)
        assert config.max_cascade_lines == 10  # default

    def test_env_max_cascade_lines_non_numeric(self, tmp_path, monkeypatch):
        """Env var with a non-numeric cap is ignored."""
        monkeypatch.setenv("DBT_PLAN_MAX_CASCADE_LINES", "abc")
        config = Config.load(tmp_path)
        assert config.max_cascade_lines == 10  # default

    def test_warning_exit_code_rejects_negative(self, tmp_path):
        """Negative warning_exit_code is rejected (shell incompatible)."""
        (tmp_path / ".dbt-plan.yml").write_text("warning_exit_code: -1\n")
        config = Config.load(tmp_path)
        assert config.warning_exit_code == 2  # default

    def test_warning_exit_code_rejects_over_255(self, tmp_path):
        """Exit code > 255 is rejected (shell truncates to 8 bits)."""
        (tmp_path / ".dbt-plan.yml").write_text("warning_exit_code: 999\n")
        config = Config.load(tmp_path)
        assert config.warning_exit_code == 2  # default

    def test_env_warning_exit_code_rejects_negative(self, tmp_path, monkeypatch, capsys):
        """Out-of-range env override falls back cleanly and warns on stderr."""
        (tmp_path / ".dbt-plan.yml").write_text("warning_exit_code: 0\n")
        for bad in ("-5", "256"):
            monkeypatch.setenv("DBT_PLAN_WARNING_EXIT_CODE", bad)
            config = Config.load(tmp_path)
            assert config.warning_exit_code == 0
            err = capsys.readouterr().err
            assert "DBT_PLAN_WARNING_EXIT_CODE" in err
            assert bad in err

    def test_env_warning_exit_code_non_numeric(self, tmp_path, monkeypatch, capsys):
        """Non-numeric env override falls back cleanly and warns on stderr."""
        (tmp_path / ".dbt-plan.yml").write_text("warning_exit_code: 0\n")
        monkeypatch.setenv("DBT_PLAN_WARNING_EXIT_CODE", "warn")
        config = Config.load(tmp_path)
        assert config.warning_exit_code == 0
        err = capsys.readouterr().err
        assert "DBT_PLAN_WARNING_EXIT_CODE" in err
        assert "warn" in err

    def test_env_compile_command(self, tmp_path, monkeypatch):
        """DBT_PLAN_COMPILE_COMMAND overrides compile command."""
        monkeypatch.setenv("DBT_PLAN_COMPILE_COMMAND", "uv run dbt compile")
        config = Config.load(tmp_path)
        assert config.compile_command == "uv run dbt compile"

    def test_file_no_color(self, tmp_path):
        """no_color setting from config file."""
        (tmp_path / ".dbt-plan.yml").write_text("no_color: true\n")
        config = Config.load(tmp_path)
        assert config.no_color is True

    def test_file_compile_command(self, tmp_path):
        """compile_command setting from config file."""
        (tmp_path / ".dbt-plan.yml").write_text("compile_command: poetry run dbt compile\n")
        config = Config.load(tmp_path)
        assert config.compile_command == "poetry run dbt compile"

    def test_file_warning_exit_code_non_numeric(self, tmp_path):
        """Non-numeric warning_exit_code in config file is ignored."""
        (tmp_path / ".dbt-plan.yml").write_text("warning_exit_code: abc\n")
        config = Config.load(tmp_path)
        assert config.warning_exit_code == 2  # default

    def test_line_without_colon_warns(self, tmp_path, capsys):
        """Config lines without colon separator warn and do not stop parsing."""
        (tmp_path / ".dbt-plan.yml").write_text("this line has no separator\nformat: json\n")
        config = Config.load(tmp_path)
        assert config.format == "json"
        assert ":1: warning: cannot understand setting" in capsys.readouterr().err

    def test_unreadable_config_file(self, tmp_path):
        """Unreadable config cannot silently replace the user's policy."""
        config_path = tmp_path / ".dbt-plan.yml"
        config_path.mkdir()  # directory, not a file → OSError on read
        with pytest.raises(ConfigError, match="Could not read configuration"):
            Config.load(tmp_path)

    def test_bom_prefixed_config_file(self, tmp_path):
        """BOM at start of config file should not corrupt the first key."""
        (tmp_path / ".dbt-plan.yml").write_bytes(b"\xef\xbb\xbfdialect: postgres\nformat: json\n")
        config = Config.load(tmp_path)
        assert config.dialect == "postgres"
        assert config.format == "json"


# `include_packages` used to be settable here, from the file and from
# DBT_PLAN_INCLUDE_PACKAGES. It never checked package models -- it widened the
# manifest index while the compiled scan stayed on the root project -- so it was
# removed in 0.11.0. What replaces those two tests lives in
# tests/test_include_packages_removed.py: the key is still recognised, warns that
# it is ignored, and no longer appears on Config at all.
