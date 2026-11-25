import ast
import sys
from pathlib import Path

import pytest

DOMAIN = Path(__file__).parent.parent / "src" / "transcript" / "domain"

IO_MODULES_OF_THE_STANDARD_LIBRARY = frozenset(
    {
        "asyncio",
        "http",
        "io",
        "os",
        "shutil",
        "socket",
        "sqlite3",
        "subprocess",
        "tempfile",
        "urllib",
    }
)


def imported_modules(source: str) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            modules.add(node.module)
    return modules


def may_be_imported_by_the_domain(module: str) -> bool:
    top_level = module.split(".", maxsplit=1)[0]
    if top_level == "transcript":
        return module == "transcript.domain" or module.startswith("transcript.domain.")
    return top_level in sys.stdlib_module_names and top_level not in (
        IO_MODULES_OF_THE_STANDARD_LIBRARY
    )


def modules_the_domain_may_not_import(source: str) -> set[str]:
    return {
        module for module in imported_modules(source) if not may_be_imported_by_the_domain(module)
    }


@pytest.mark.parametrize(
    "path", sorted(DOMAIN.rglob("*.py")), ids=lambda path: str(path.relative_to(DOMAIN))
)
def test_domain_imports_only_itself_and_the_standard_library_without_io(path: Path) -> None:
    assert modules_the_domain_may_not_import(path.read_text()) == set()


def test_an_import_of_a_library_is_refused_in_the_domain() -> None:
    source = "import httpx\nfrom sqlalchemy import select"
    assert modules_the_domain_may_not_import(source) == {"httpx", "sqlalchemy"}


def test_an_import_of_io_from_the_standard_library_is_refused_in_the_domain() -> None:
    source = "import os\nfrom urllib.request import urlopen"
    assert modules_the_domain_may_not_import(source) == {"os", "urllib.request"}


def test_an_import_of_an_adapter_or_the_configuration_is_refused_in_the_domain() -> None:
    source = "from transcript.adapters.whisper import Whisper\nimport transcript.config"
    assert modules_the_domain_may_not_import(source) == {
        "transcript.adapters.whisper",
        "transcript.config",
    }


def test_an_import_of_the_standard_library_or_the_domain_is_allowed() -> None:
    source = "import enum\nfrom dataclasses import dataclass\nfrom transcript.domain.x import y"
    assert modules_the_domain_may_not_import(source) == set()
