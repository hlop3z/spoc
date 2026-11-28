"""
Isolation scopes, promoted from the suite's proven fixtures.

Everything here composes the kernel's public API. The isolation scope owns the
process state a boot mutates — import search paths and loaded modules — and
guarantees restoration on every exit path; the kernel itself never touches
``sys.path`` (that contract is pinned by the kernel's own tests).
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..core.declaration import KindSpec
from ..framework import Framework

__all__ = ["MissingDependencyError", "import_state", "isolated"]


class MissingDependencyError(ImportError):
    """A capability is supported, but the extra that enables it is not installed.

    Mirrors the ``spoc.formats`` contract: name the extra to install, never
    leak a transitive ``ImportError``.
    """

    def __init__(self, capability: str, extra: str) -> None:
        self.capability, self.extra = capability, extra
        super().__init__(
            f"{capability} requires the {extra!r} extra, which is not "
            f'installed. Install it with: pip install "spoc[{extra}]"'
        )


def dump_toml(value: dict[str, Any]) -> str:
    """Serialize a dict to TOML text, or refuse loudly without the extra."""
    try:
        import tomli_w
    except ImportError as exc:
        raise MissingDependencyError(
            "the test harness's TOML emission", "toml"
        ) from exc
    return tomli_w.dumps(value)


@contextmanager
def import_state() -> Iterator[None]:
    """Snapshot ``sys.path`` and ``sys.modules``; restore both on exit.

    The building block under :func:`isolated`, exposed for suites that manage
    framework lifecycles themselves but still must not leak app imports
    between tests.
    """
    path_before = list(sys.path)
    modules_before = set(sys.modules)
    try:
        yield
    finally:
        sys.path[:] = path_before
        for name in set(sys.modules) - modules_before:
            del sys.modules[name]


@contextmanager
def isolated(
    base_dir: Path | str,
    *kinds: str | KindSpec,
    framework: Framework | None = None,
    start: bool = True,
    mode: str | None = None,
) -> Iterator[Framework]:
    """Yield a framework booted against `base_dir`, torn down on every exit.

    The scope makes `base_dir` importable (exactly as a real entry point's
    script directory would be), snapshots ``sys.path`` and ``sys.modules``,
    and on exit — normal or exceptional — shuts the framework down and
    restores both snapshots, so consecutive scopes observe nothing from each
    other.

    Pass ``kinds`` to have the scope construct the framework, or a prebuilt
    ``framework=`` to configure declaration (hooks, :class:`KindSpec`) first —
    stating both is contradictory and refused. ``start=False`` yields an inert
    framework for tests that exercise boot itself.

    ``mode=`` boots that mode instead of the tree's ``spoc.mode``. Nothing is
    written to the tree, so concurrent scopes in separate processes (such as
    pytest-xdist workers) can boot one tree in different modes. Scopes on
    threads of one process still share ``sys.path`` and ``sys.modules``, so
    run those one after another. Without ``mode=``, ``SPOC_MODE`` applies
    exactly as it does to a real boot.
    """
    if framework is not None and kinds:
        raise ValueError("state kinds or pass a prebuilt framework, not both")
    base = Path(base_dir)
    fw = framework if framework is not None else Framework(*kinds)

    with import_state():
        sys.path.insert(0, str(base))
        try:
            if start:
                fw.start(base, mode)
            yield fw
        finally:
            if fw.started:
                fw.shutdown()
