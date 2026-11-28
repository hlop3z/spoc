"""
Choosing the mode without rewriting spoc.toml.

Precedence is argument > ``SPOC_MODE`` > the file's ``spoc.mode`` > the
default. Every boot surface — ``start``, ``astart``, the collect-only boot, the
diagnostics, the projection, the stubs, the test scope — takes the same
argument, and none of them writes to the tree.
"""

import asyncio
from pathlib import Path

import pytest

from spoc import ConfigurationError
from spoc.cli import main as cli_main
from spoc.diagnostics import check, explain, list_records
from spoc.projection import project as project_registry
from spoc.stubs import render
from spoc.testing import ProjectTree, isolated

pytestmark = pytest.mark.usefixtures("clean_sys_path_and_modules")

MODELS = """
    from spoc import component

    @component(kind="models")
    class Post:
        ...
"""

FRAMEWORK = 'import spoc\nframework = spoc.Framework("models")\nmodel = framework.kind("models")\n'


def tree(
    tmp_path: Path,
    config: dict | None = None,
    files: dict[str, str] | None = None,
) -> Path:
    """`blog` installs only in development; staging installs nothing."""
    base = ProjectTree(
        apps={"blog": {"models": MODELS}},
        config=config
        if config is not None
        else {"mode": "development", "apps": {"development": ["blog"]}},
    ).build(tmp_path)
    (base / "framework.py").write_text(FRAMEWORK, encoding="utf-8")
    for relative, text in (files or {}).items():
        path = base / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return base


def config_bytes(base: Path) -> bytes:
    return (base / "config" / "spoc.toml").read_bytes()


# ── Precedence and provenance ─────────────────────────────────────────────


def test_argument_boots_the_named_mode_without_touching_the_file(tmp_path):
    base = tree(tmp_path)
    before = config_bytes(base)
    with isolated(base, "models", start=False) as fw:
        fw.start(base, mode="staging")
        assert fw.installed_apps == []
        assert fw.config is not None
        assert fw.config.project["mode"] == "staging"
        assert fw.config.mode_source == "argument"
    assert config_bytes(base) == before


def test_environment_variable_overrides_the_file(tmp_path, monkeypatch):
    base = tree(tmp_path)
    monkeypatch.setenv("SPOC_MODE", "staging")
    with isolated(base, "models") as fw:
        assert fw.config is not None
        assert fw.config.project["mode"] == "staging"
        assert fw.config.mode_source == "environment"


def test_argument_wins_over_the_environment_variable(tmp_path, monkeypatch):
    base = tree(tmp_path)
    monkeypatch.setenv("SPOC_MODE", "production")
    with isolated(base, "models", mode="staging") as fw:
        assert fw.config is not None
        assert fw.config.project["mode"] == "staging"
        assert fw.config.mode_source == "argument"


def test_an_empty_environment_variable_counts_as_unset(tmp_path, monkeypatch):
    base = tree(tmp_path)
    monkeypatch.setenv("SPOC_MODE", "")
    with isolated(base, "models") as fw:
        assert fw.config is not None
        assert fw.config.project["mode"] == "development"
        assert fw.config.mode_source == "file"


def test_a_mode_absent_from_the_file_reports_the_default(tmp_path):
    base = tree(tmp_path, config={"apps": {"development": ["blog"]}})
    (base / "config" / "spoc.toml").write_text(
        '[spoc.apps]\ndevelopment = ["blog"]\n', encoding="utf-8"
    )
    with isolated(base, "models") as fw:
        assert fw.config is not None
        assert fw.config.project["mode"] == "development"
        assert fw.config.mode_source == "default"


def test_the_override_lasts_one_boot(tmp_path):
    base = tree(tmp_path)
    with isolated(base, "models", start=False) as fw:
        fw.start(base, mode="staging")
        fw.shutdown()
        fw.start(base)
        assert fw.installed_apps == ["blog"]
        assert fw.config is not None
        assert fw.config.mode_source == "file"


def test_the_environment_table_follows_the_override(tmp_path):
    base = tree(
        tmp_path,
        files={
            "config/.env/development.toml": '[env]\nname = "dev"\n',
            "config/.env/staging.toml": '[env]\nname = "stage"\n',
        },
    )
    with isolated(base, "models", mode="staging") as fw:
        assert fw.config is not None
        assert fw.config.environment == {"name": "stage"}


def test_astart_takes_the_override(tmp_path):
    base = tree(tmp_path)
    with isolated(base, "models", start=False) as fw:

        async def boot() -> None:
            await fw.astart(base, mode="staging")
            assert fw.installed_apps == []
            await fw.ashutdown()

        asyncio.run(boot())


# ── Validation ────────────────────────────────────────────────────────────


def test_an_empty_argument_is_refused(tmp_path):
    base = tree(tmp_path)
    with (
        isolated(base, "models", start=False) as fw,
        pytest.raises(ConfigurationError, match="empty"),
    ):
        fw.start(base, mode="")


def test_an_unknown_override_names_where_it_came_from(tmp_path, monkeypatch):
    base = tree(tmp_path)
    monkeypatch.setenv("SPOC_MODE", "stagign")
    with (
        isolated(base, "models", start=False) as fw,
        pytest.raises(ConfigurationError, match=r"'stagign'.*SPOC_MODE"),
    ):
        fw.start(base)


def test_the_mode_is_validated_before_its_env_file_is_read(tmp_path):
    """An unknown mode must never become a path the loader opens: the
    unreadable `bogus.toml` below would fail differently if it were read."""
    base = tree(tmp_path, files={"config/.env/bogus.toml": "this is = not [toml"})
    with (
        isolated(base, "models", start=False) as fw,
        pytest.raises(ConfigurationError, match="Unknown mode 'bogus'"),
    ):
        fw.start(base, mode="bogus")


def test_a_path_shaped_mode_is_refused_as_an_unknown_mode(tmp_path):
    base = tree(tmp_path, files={"config/secret.toml": '[env]\nkey = "leaked"\n'})
    with (
        isolated(base, "models", start=False) as fw,
        pytest.raises(ConfigurationError, match="Unknown mode"),
    ):
        fw.start(base, mode="../secret")


def test_an_override_with_no_config_file_says_the_file_is_missing(tmp_path):
    base = tmp_path / "empty"
    base.mkdir()
    with (
        isolated(base, "models", start=False) as fw,
        pytest.raises(ConfigurationError, match=r"No spoc\.toml"),
    ):
        fw.start(base, mode="testing")


def test_a_mode_with_no_app_list_is_valid(tmp_path):
    """Validation is against the mode set, not the `[spoc.apps]` keys."""
    base = tree(tmp_path)
    with isolated(base, "models", mode="production") as fw:
        assert fw.installed_apps == []


# ── Every boot surface takes it ───────────────────────────────────────────


def test_projection_takes_the_override(tmp_path):
    base = tree(tmp_path)
    assert project_registry(base).components
    assert project_registry(base, mode="staging").components == ()


def test_diagnostics_take_the_override(tmp_path):
    base = tree(tmp_path)
    assert list_records(base, mode="staging") == []
    assert not check(base, mode="stagign").ok
    with pytest.raises(Exception, match="blog"):
        explain("models:blog.post", base, mode="staging")


def test_stubs_take_the_override(tmp_path):
    base = tree(tmp_path)
    _, _, manifest = render(base, mode="staging")
    assert manifest.entries == ()


@pytest.mark.parametrize("command", ["check", "list", "projection", "stubs"])
def test_every_booting_command_accepts_mode(tmp_path, command, capsys):
    base = tree(tmp_path)
    before = config_bytes(base)
    args = [command, str(base), "--mode", "staging"]
    if command == "stubs":
        args.append("--check")
    code = cli_main(args)
    # `stubs --check` fails (no stub yet); what matters is the flag parsed.
    assert code in (0, 1)
    assert config_bytes(base) == before
    if command == "list":
        assert capsys.readouterr().out == ""
