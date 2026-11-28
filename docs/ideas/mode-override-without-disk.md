# Idea: choose the mode without rewriting spoc.toml

> **Status: shipped (unreleased), 2026-11-28.** Option 3 landed: `mode=` on
> `start`/`astart` and every other boot, `SPOC_MODE`, and `--mode` on the
> booting commands. The argument wins over the variable, which wins over the
> file. `Config.mode_source` reports where the mode came from.
> `spoc.testing.mode` is deleted; use `isolated(..., mode=)`. The edge cases
> below were each resolved as described, and `tests/test_mode_override.py`
> pins them. Requested by zmag (the FastAPI framework built on spoc, in
> `../fastapi-template`), 2026-11-27.

## Problem

The only way to run a tree under a different mode is to change `spoc.mode` in
`spoc.toml`. `_build_config` (`src/spoc/framework.py`) reads the mode from the
loaded file and passes it on to `load_environment`. Nothing at `start()` or in
the environment can override it.

`spoc.testing.mode(base_dir, name)` (`src/spoc/testing/core.py`) works around
this. It rewrites the file on entry and restores the original bytes on exit.
That has costs:

- It writes to the user's project tree. A crash, or a killed test process,
  can leave `spoc.toml` in the wrong mode.
- It isn't safe under concurrency. Two scopes on the same tree, such as
  parallel tests (pytest-xdist) or two clients, overwrite each other's file.
- It needs the `toml` extra (`MissingDependencyError`) only so it can write
  TOML back out.
- It re-serializes the file, so comments and formatting are lost until the
  file is restored.

zmag hits all of these. Its `zmag.testing.client(base_dir, mode=...)` wraps
`spoc.testing.mode`, so it needs a `zmag[testing]` extra and has to document
"do not run two `mode=` clients on the same project concurrently".

## What zmag needs

A way to say "boot this tree as mode X" that never touches disk. Options:

1. **Argument:** `framework.start(base_dir, mode="testing")`. This is explicit,
   scoped to one boot and naturally concurrency-safe. zmag's
   `booted(base_dir, mode=...)` would pass it straight through.
2. **Environment variable:** `SPOC_MODE=testing` overrides `spoc.mode`. It also
   helps deployments (one image, mode chosen per environment), but it's
   process-global, so it isn't enough for concurrent scopes in one process.
3. **Both:** the argument wins over the env var, which wins over the file.

Option 3 (or 1 alone) covers zmag. Whatever ships, `spoc.testing.mode` could
become a thin wrapper over it, or be deprecated.

## Things to decide here

- Precedence, if there's more than one source, and whether `framework.config`
  should report where the mode came from (useful for `zmag config show`).
- Validation: an override naming a mode outside the effective mode set
  (`[spoc.modes]` merged over `DEFAULT_MODES`) should fail the same way a bad
  file value does today. The check is against the mode set, not `[spoc.apps]`
  keys. `staging` with no `[spoc.apps.staging]` is valid today and should stay
  valid.
- Where the override goes in. Both reads (`_build_config` and `_app_entries`
  at line 628) go through `config.project`. Writing the override into
  `config.project["mode"]` inside `_build_config` covers both, and keeps
  `fw.config.project["mode"]` truthful (`docs/docs/tools/testing.md` asserts on
  it). Leaving the dict alone and threading the override separately would make
  that field report the file's mode while the boot runs another one.

## Edge cases the first draft missed

- **Boots that aren't `start()`.** `discovery_only` (used by
  `spoc.projection.project` and the stub generator), `spoc.diagnostics.check`,
  `list_records` and `explain` all boot from `base_dir` alone. With an argument
  only on `start`/`astart`, `spoc stubs`, `spoc check` and `spoc list` can't
  describe a non-file mode, and modes install different apps, so the stubs
  differ. The argument has to reach `_boot_discovery`, plus a `--mode` flag on
  those CLIs. An env var covers them for free, which is a point in favor of
  option 3.
- **The env file is read before the mode is validated.** `_build_config` calls
  `load_environment` (which opens `.env/{mode}.toml`) before `_collect_apps`
  rejects an unknown mode. A typo'd override reads a file, falls back to
  `default.toml` (and warns only under `echo`), and only then fails. Once
  `SPOC_MODE` is an input, the mode string also becomes a path component
  (`SPOC_MODE=../x`). Validate the mode against the mode set first, then load
  the environment.
- **An empty value.** Decide whether `SPOC_MODE=""` means unset or is an error.
  `mode=None` should mean "no override". `mode=""` should be refused, not
  treated as falsy.
- **A missing `spoc.toml`.** The tree boots on defaults (`development`, no
  apps). An override to a custom mode like `testing` then fails as
  `Unknown mode`, because the custom modes are only declared in the missing
  file. That's correct, but the error should say no file was found, or it
  looks like the override is broken. (Today `spoc.testing.mode` raises
  `FileNotFoundError` here instead.)
- **The env var leaking into test suites.** If the env var beats the file, a
  stray `SPOC_MODE` in a developer's shell or in CI overrides every
  `ProjectTree` (which pins `development`) across spoc's own suite and zmag's.
  Either `spoc.testing.isolated` clears or ignores it, or the suite's conftest
  does. Pick one deliberately.
- **Restarts.** `_reset` clears `config`, so the override lasts one boot. After
  `shutdown()`, a plain `start(base)` goes back to the file's mode. That's the
  right behavior, but document it.
- **"Concurrency-safe" overstates it.** The argument makes the *config*
  per-boot, but `isolated` and `import_state` snapshot and restore the
  process-global `sys.path` and `sys.modules`. Two scopes on threads in one
  process still clobber each other. Module-level code also runs once per
  process, so a module first imported under mode X stays cached under mode Y.
  pytest-xdist is fine (it runs separate processes). Two clients in one
  process are only safe if they boot one after another. zmag's docstring
  warning shrinks; it doesn't disappear.
- **What replaces `spoc.testing.mode`.** A context manager can't influence
  `start()` without global state (a contextvar), which brings back the
  concurrency problem. The no-back-compat route is `isolated(base, ...,
  mode=)` passing the argument through, and deleting `testing.mode`. The
  `toml` extra stays in spoc regardless: `ProjectTree` still writes TOML
  through `dump_toml`. zmag can drop `zmag[testing]` only if it doesn't also
  build trees.
- **Provenance.** `Config` is a frozen dataclass. Reporting the source (`arg` /
  `env` / `file` / `default`) means adding a field such as `mode_source`.
  `default` is a separate case: the key is absent from the file, or there's no
  file at all.

## Once it ships (zmag's side)

`zmag.testing.client(mode=)` and `booted` pass the mode through, stop
rewriting `spoc.toml`, drop the concurrency warning from the docstring, and
the `zmag[testing]` extra can probably go.
