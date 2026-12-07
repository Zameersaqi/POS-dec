"""Test runner for Bedsheet POS v3.3 executing all test suites."""
from __future__ import annotations

import importlib
import inspect
import os
import shutil
import sys
import tempfile
import types
from pathlib import Path

# Pytest minimal stub for offline test execution
class _PytestStub(types.ModuleType):
    class raises:
        def __init__(self, exc_cls, match=None):
            self.exc_cls = exc_cls
            self.match = match
        def __enter__(self):
            return self
        def __exit__(self, exc_type, exc_val, exc_tb):
            if exc_type is None:
                raise AssertionError(f"Expected {self.exc_cls} was not raised")
            if not issubclass(exc_type, self.exc_cls):
                return False
            if self.match and self.match not in str(exc_val):
                raise AssertionError(f"Pattern '{self.match}' not in '{exc_val}'")
            return True

    @staticmethod
    def fail(msg=""):
        raise AssertionError(msg)

    class mark:
        @staticmethod
        def parametrize(*a, **k):
            return lambda fn: fn

sys.modules["pytest"] = _PytestStub("pytest")

project_root = Path(__file__).resolve().parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

test_files = sorted(project_root.glob("tests/test_*.py"))
total_passed = 0
total_failed = 0
failures: list[tuple[str, str, Exception]] = []

for tf in test_files:
    mod_name = f"tests.{tf.stem}"
    try:
        mod = importlib.import_module(mod_name)
    except Exception as exc:
        print(f"[FAIL TO IMPORT] {mod_name}: {exc}")
        failures.append((mod_name, "import", exc))
        continue

    test_funcs = [
        getattr(mod, name)
        for name in dir(mod)
        if name.startswith("test_") and callable(getattr(mod, name))
    ]

    print(f"\nRunning {len(test_funcs)} test(s) from {tf.name}:")
    for fn in test_funcs:
        sig = inspect.signature(fn)
        tmp_dir = None
        try:
            if "tmp_path" in sig.parameters:
                tmp_dir = Path(tempfile.mkdtemp(prefix="bpos_test_"))
                fn(tmp_path=tmp_dir)
            else:
                fn()
            total_passed += 1
            print(f"  ✓ {fn.__name__}")
        except Exception as exc:
            total_failed += 1
            print(f"  ✗ {fn.__name__}: {exc}")
            failures.append((tf.name, fn.__name__, exc))
        finally:
            if tmp_dir and tmp_dir.exists():
                shutil.rmtree(tmp_dir, ignore_errors=True)

print("\n" + "=" * 60)
print(f"Test Summary: {total_passed} PASSED, {total_failed} FAILED (Total: {total_passed + total_failed})")
print("=" * 60)

if failures:
    print("\nFailures:")
    for file, name, exc in failures:
        print(f"  • {file} -> {name}: {exc}")
    sys.exit(1)
else:
    print("\nALL TESTS PASSED CLEANLY!")
    sys.exit(0)
