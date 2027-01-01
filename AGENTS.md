# Repository Guidelines

## Project Structure & Module Organization

`sentinel/` contains the Python application: monitoring, diagnosis, recovery, notifications, SQLite storage, and the local web API. Recovery playbooks are in `sentinel/recovery/playbooks/`; the packaged GUI is in `sentinel/interface/static/`. React/Vite source lives in `frontend/src/`. Python tests are in `tests/` and use `test_*.py`; frontend tests sit beside source and use Node’s built-in test runner. `docs/`, `demos/`, and `demo-app/` hold project documentation and demonstration fixtures.

## Build, Test, and Development Commands

- `python -m pytest` runs the Python test suite.
- `pip install -e .` installs the CLI from the working tree; `sentinel demo` runs the self-contained demo.
- `sentinel gui --no-browser` starts the local interface without opening a browser.
- In `frontend/`, `npm test` runs helper tests, `npm run dev` starts Vite, and `npm run build` updates the packaged static UI. Commit generated UI output when changing frontend source.

## Coding Style & Naming Conventions

Follow surrounding conventions: four spaces and `snake_case` for Python, `PascalCase` for React components, and `camelCase` for JavaScript functions and values. Keep modules focused on their existing package responsibilities. Use descriptive names consistent with nearby code; no formatter or linter is configured in the project metadata.

## Testing Guidelines

Add or update focused pytest cases under `tests/` for Python behavior, named `test_<area>.py`. Frontend helper tests use Node’s test runner and the `*.test.js` convention. Run `python -m pytest` for backend changes and `npm test` in `frontend/` for frontend changes; run the frontend build when modifying UI source. CI runs pytest on Python 3.12.

## Commit & Pull Request Guidelines

Recent commits use concise imperative summaries, often prefixed with the feature or area (for example, “Add Docker Compose support”). Keep commits similarly specific. Pull requests should explain user-visible behavior and rationale, list relevant test/build commands and results, link related issues when available, and include screenshots for UI changes.

## Security & Configuration

Use `.env.example` as the configuration reference; never commit real credentials or webhook URLs. Preserve the project’s secret-handling behavior: environment-variable values should not be stored in diagnostics or tickets. Keep Docker actions and recovery changes covered by focused tests.
