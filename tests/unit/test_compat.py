"""Guards the Python 3.8 compatibility promise (the full suite is also run on 3.8/3.9/3.11/3.12)."""
import ast
import re
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"


def test_all_sources_parse_as_python_38():
    for f in APP.rglob("*.py"):
        ast.parse(f.read_text(encoding="utf-8"), filename=str(f), feature_version=(3, 8))


def test_no_runtime_only_newer_python_apis():
    forbidden = [r"\bremoveprefix\(", r"\bremovesuffix\(", r"functools\.cache\b", r"zip\([^)]*strict=", r"\.is_relative_to\(",
                 r"\bmath\.lcm\b", r"\bdatetime\.UTC\b"]
    for f in APP.rglob("*.py"):
        src = f.read_text(encoding="utf-8")
        for pat in forbidden:
            assert not re.search(pat, src), (f.name, pat)
        # onexc= only inside the version-guarded helper
        if "onexc=" in src:
            assert f.name == "manager.py" and "sys.version_info >= (3, 12)" in src


def test_modules_with_pep604_annotations_use_future_import():
    for f in APP.rglob("*.py"):
        src = f.read_text(encoding="utf-8")
        if re.search(r"(:|->)\s*[\w\[\], .]+ \| None", src):
            assert "from __future__ import annotations" in src, f.name


def test_runtime_evaluated_models_avoid_new_syntax():
    for name in ("database/models.py", "core/config.py"):
        src = (APP / name).read_text(encoding="utf-8")
        for m in re.finditer(r"(Mapped\[[^\]]*\||Field\([^)]*\|)", src):
            raise AssertionError((name, m.group(0)))
        assert not re.search(r":\s*(list|dict|set|tuple)\[[^\]]+\]\s*=\s*Field", src), name
