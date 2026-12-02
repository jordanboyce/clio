# Browser tests

These start Clio from this checkout and drive its built frontend in a real
browser. They check that the pieces a person relies on are wired together:
upload and indexing, Find, Ask with its citations and answer checks, source
selection, older revisions, agent tokens and MCP, and collections.

```bash
pip install -r requirements.txt -r requirements-dev.txt -r requirements-e2e.txt
cd frontend && npm ci && npm run build && cd ..
python -m pytest e2e -q
```

About 15 tests, under a minute once the search model is on disk.

## What a run sets up

- **Clio on a free port** with a throwaway data folder and no `.env`, so
  nothing in your checkout's settings or data is read or changed.
- **A stand-in model** ([stub_model.py](stub_model.py)) behind
  `OLLAMA_BASE_URL`. A test scripts the answer it wants before asking, so
  Ask is checked exactly: `{cite:01-equipment-policy}` in a script becomes
  the `[Source N]` of that passage. Everything else (retrieval, the answer
  check, the page) is the real thing.
- **The small local search model** (`all-MiniLM-L6-v2`), copied from
  `CLIO_E2E_MODEL_CACHE` or `data/models` when it is there, otherwise
  downloaded once.
- **Two test collections**, loaded through the ordinary upload endpoint:
  the welcome screen's sample set (`frontend/public/samples`) and the
  fictional supplier-quality records (`tests/fixtures/quality_bench`).

## Options

| Variable | Effect |
| --- | --- |
| `CLIO_E2E_BROWSER_CHANNEL` | `msedge`, `chrome`, or `chromium` for Playwright's own. Default: Edge on Windows when installed, else Playwright's Chromium |
| `CLIO_E2E_HEADED=1` | Show the browser |
| `CLIO_E2E_MODEL_CACHE` | Folder holding `fastembed/`; a downloaded model is copied back there |
| `CLIO_E2E_ARTIFACTS` | Where a failing test leaves its screenshot and the server's log (default `e2e/artifacts`) |

These tests are not part of `python -m pytest` (which runs `tests/`), and
they need the built frontend: a stale `frontend/dist` tests stale code.
