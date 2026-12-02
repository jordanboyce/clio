# Collection transfer verification

Use this checklist before shipping changes to export, import, classification,
or collection lifecycle code. Run against throwaway data, never a deployment's
`.env` or real collections.

## Contracts

- A source's classification and sensitivity decisions survive a bundle round
  trip, collection copy, folder update, and re-index. Unknown classification
  markings remain local only. A lower automatic sensitivity suggestion must
  not lower a collection's label; explicit document overrides retain their
  existing semantics.
- A local-only collection cannot reach a website export or an outside model,
  app, or agent. Check the whole collection, including source-level markings,
  while an update is queued and while its rows are being replaced.
- A held source and answers derived from its passages do not travel in an
  export or a reader's copy. An inability to verify citations is not permission
  to carry their derived text.
- A portable import creates a distinct collection. Repeated imports must have
  distinguishable names, and source files sharing a filename must have
  independent stored bytes. Deleting either must leave the other intact.
- A failed or cancelled job must not masquerade as a completed copy, strand
  unsearchable imported text, or discard the only persisted copy of a marking.
- Validate an entire settings or governance request before changing fields or
  recording successful-change audit events. Omitted PATCH fields stay alone.
- A collection's tasks and skills cite the sources that govern or teach them.
  They ride the collection's own metadata, so a bundle or copy carries them;
  one whose cited source stays behind is left behind, and deleting a skill
  unlinks it from every task rather than leaving a dangling reference.
- Preview and download must agree about readiness. Static passage and vector
  counts, ordering, dimensions, and checksums must agree. Generated pages and
  source filenames must not collide.
- Public source links never contain credentials. Imported names, timestamps,
  and metadata remain untrusted when rendered into HTML, XML, or a filesystem.

## Commands

From the checkout root on Windows:

```bash
venv/Scripts/python.exe -m pytest tests/test_collection_bundle.py tests/test_zz_audit_bundle.py tests/test_zz_audit_marking.py tests/test_zz_audit_static.py -q
venv/Scripts/python.exe -m pytest tests/test_clone_safety.py tests/test_sync_governance_restart.py tests/test_collection_settings_hardening.py -q
venv/Scripts/python.exe -m pytest tests/test_tasks_skills.py -q
venv/Scripts/python.exe -m pytest tests/test_static_export_names.py tests/test_static_export_performance.py tests/test_static_book.py -q
```

The `test_zz_audit_*` files are the inherited reproduction ledger. Some contain
exploratory probes as well as regression assertions; they do not replace the
existing feature suites or the focused safety regressions.

Frontend and browser verification:

```bash
cd frontend
npm test -- --maxWorkers=2
npm run lint
npm run build
cd ..
venv/Scripts/python.exe -m pytest e2e/test_collection_transfer.py -q
```

`e2e/conftest.py` starts the real application on a free port with an isolated data
folder and a real local search model. The transfer test marks a source through
the UI, verifies website refusal, downloads a bundle, imports it twice, and
checks searchable text and preserved markings. A separate test downloads a
public static export and checks its passage and vector integrity. No external
chat model is required for these flows.

Run the complete backend suite separately and report failures rather than
calling a focused green run a full-suite pass:

```bash
venv/Scripts/python.exe -m pytest tests -q --tb=short
```

## Performance checks

```bash
venv/Scripts/python.exe -m pytest tests/test_zz_audit_static.py -q -s -k timing
```

These synthetic probes exercise a 300-source static export and a collection list
with approximately 200 collections. Embeddings are deterministic stand-ins.
Export times measure packaging, not model inference. Compare profiles as well
as wall time because antivirus, disk caching, and concurrent test processes
change timings. In particular, do not reopen every generated Markdown page just
to assemble `llms-full.txt`, and do not reload collection counts and storage when
a list's marking summary already has the collection row.
