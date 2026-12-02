# M0 learning note: why the boring foundation matters

## Concepts
- **Pinned dependencies (`uv.lock`)**: the exact version of every package, so CI, your laptop
  and a container build install identical code. Without it, "works on my machine" bugs appear
  when a library releases a new version.
- **Linting vs formatting vs type checking**: ruff format makes code look the same; ruff check
  finds likely bugs (unused imports, mutable default args, `assert` in production code);
  mypy proves types line up before runtime. Each catches a different class of mistakes.
- **`src/` layout**: tests import the installed package, so a missing file in the package is
  caught in CI, not in production.
- **Twelve-factor config**: configuration comes from environment variables, so one image runs
  in local, CI and cloud with different settings and secrets never live in the code.
- **Pre-commit hooks**: run the cheap checks before code leaves your machine; CI runs them
  again because hooks can be skipped.

## Try it
```bash
make install
make check
INFRAGUARD_ENVIRONMENT=ci uv run python -c "from infraguard.common.settings import Settings; print(Settings().environment)"
```

## Interview questions
1. Why commit a lockfile for an application but not necessarily for a library?
2. What does `mypy --strict` add over default mypy?
3. Why read configuration from the environment instead of a config file in the repo?
4. A CI run passes but the same commit fails on a teammate's laptop. What do you check first?
