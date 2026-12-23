import shutil
from pathlib import Path

import pytest

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture
def make_symlink():
    """Create a real symlink or skip when the platform lacks the capability."""

    def create(link: Path, target: Path, *, target_is_directory: bool = False) -> None:
        try:
            link.symlink_to(target, target_is_directory=target_is_directory)
        except NotImplementedError as exc:
            pytest.skip(f"Symbolic links are unavailable on this platform: {exc}")
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                pytest.skip("Creating symbolic links requires a Windows privilege (WinError 1314)")
            raise

    return create


@pytest.fixture
def fixture_dir():
    return FIXTURES_DIR


@pytest.fixture
def explicit_columns_sql():
    return (FIXTURES_DIR / "explicit_columns.sql").read_text(encoding="utf-8")


@pytest.fixture
def select_star_sql():
    return (FIXTURES_DIR / "select_star.sql").read_text(encoding="utf-8")


@pytest.fixture
def variant_access_sql():
    return (FIXTURES_DIR / "variant_access.sql").read_text(encoding="utf-8")


@pytest.fixture
def dbt_project(tmp_path):
    """Copy dbt project to tmp_path so each test has a clean copy."""
    project = tmp_path / "dbt_project"
    shutil.copytree(Path(__file__).parent / "dbt_project", project)
    # Clean any leftover artifacts
    for d in ["target", ".dbt-plan", "logs"]:
        p = project / d
        if p.exists():
            shutil.rmtree(p)
    return project
