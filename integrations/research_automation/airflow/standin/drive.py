"""Drive the stand-in test stack through real Airflow runs and check what they leave. TESTS ONLY.

    python standin/drive.py first unchanged retry failure deadline clear lock queue outside backstop \
                            empty transient ambiguous citation restart leaks
    python standin/drive.py all

Run from the airflow folder, after `python setup_pilot.py --standin` and
`docker compose ... up -d --wait` (see docker-compose.standin.yaml).

What is real here: Airflow (scheduler, executor, pool, retries, the metadata
database, the UI's API with its login), the package, the ledger on its volume,
and the lock across containers. What is not: Clio. The server on the other end
is the stand-in, so nothing here is evidence about a real deployment.

Each step is triggered through Airflow's own API on 127.0.0.1, as a person at
the UI would, and judged by Airflow's own record of the run, by the files on
the volume and by what the stand-in counted. Standard library only. No secret
is printed: the admin password and the stand-in's key are read from the
untracked files setup_pilot.py wrote and used without being shown.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
WORK = HERE / "standin" / "work"
COMPOSE = ["docker", "compose", "--env-file", "standin/work/stack.env",
           "-f", "docker-compose.yaml", "-f", "docker-compose.standin.yaml"]
DAG = "clio_research"
CONFIG = "/opt/clio-research/config/research.toml"
STAGES = ["preflight", "snapshot_inputs", "ingest_and_wait", "verify_retrieval", "draft_briefing"]
TASKS = STAGES + ["run_summary"]
SOURCE_MARKER = "saffron-anchor-meridian"          # in standin/sources/travel-policy.md
MODEL_WORDS = "According to the documents"         # how the stand-in's "model" starts an answer


def say(text: str) -> None:
    print(text, flush=True)


def check(condition: bool, what: str) -> None:
    say(f"    {'ok  ' if condition else 'FAIL'}  {what}")
    if not condition:
        raise SystemExit(f"check failed: {what}")


def _env(path: Path) -> dict[str, str]:
    pairs = (line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines()
             if "=" in line and not line.lstrip().startswith("#"))
    return {name.strip(): value.strip() for name, value in pairs}


def compose(*args: str, stdin: str | None = None, ok: tuple[int, ...] = (0,),
            env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    done = subprocess.run([*COMPOSE, *args], cwd=HERE, input=stdin, capture_output=True, text=True, encoding="utf-8",
                          env=None if env is None else {**os.environ, **env})
    if done.returncode not in ok:
        raise SystemExit(f"docker compose {' '.join(args[:4])} exited {done.returncode}:\n{done.stderr[-2000:]}")
    return done


# ── Airflow, through the API the UI uses ─────────────────────────────────────

_token: str | None = None


def _base() -> str:
    return f"http://127.0.0.1:{_env(WORK / 'stack.env').get('AIRFLOW_UI_PORT', '8281')}"


def api(method: str, path: str, body: dict | None = None, *, auth: bool = True) -> tuple[int, dict]:
    global _token
    if auth and _token is None:
        env = _env(WORK / "stack.env")
        status, answer = api("POST", "/auth/token", {"username": env["AIRFLOW_ADMIN_USER"],
                                                     "password": env["AIRFLOW_ADMIN_PASSWORD"]}, auth=False)
        if status not in (200, 201):
            raise SystemExit(f"could not log in to Airflow ({status})")
        _token = answer["access_token"]
    request = urllib.request.Request(_base() + path, method=method,
                                     data=None if body is None else json.dumps(body).encode("utf-8"))
    request.add_header("Content-Type", "application/json")
    if auth:
        request.add_header("Authorization", f"Bearer {_token}")
    try:
        with urllib.request.urlopen(request, timeout=30) as answer:
            raw = answer.read()
            return answer.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as error:
        return error.code, {}


def trigger(label: str, **conf) -> str:
    run_id = f"manual__{label}-{time.strftime('%H%M%S')}"
    status, _ = api("POST", f"/api/v2/dags/{DAG}/dagRuns", {"dag_run_id": run_id, "logical_date": None, "conf": conf})
    if status not in (200, 201):
        raise SystemExit(f"trigger answered {status}")
    say(f"  triggered {run_id}" + (f" with {conf}" if conf else ""))
    return run_id


def run_state(run_id: str) -> str:
    return api("GET", f"/api/v2/dags/{DAG}/dagRuns/{run_id}")[1].get("state", "?")


def tasks(run_id: str) -> dict[str, tuple[str, int]]:
    found = api("GET", f"/api/v2/dags/{DAG}/dagRuns/{run_id}/taskInstances")[1].get("task_instances", [])
    return {t["task_id"]: (str(t["state"]), int(t["try_number"])) for t in found}


def pools(run_id: str) -> dict[str, str]:
    found = api("GET", f"/api/v2/dags/{DAG}/dagRuns/{run_id}/taskInstances")[1].get("task_instances", [])
    return {t["task_id"]: t["pool"] for t in found}


def run_times(run_id: str) -> tuple[str, str]:
    run = api("GET", f"/api/v2/dags/{DAG}/dagRuns/{run_id}")[1]
    return str(run.get("start_date") or ""), str(run.get("end_date") or "")


def wait(run_id: str, limit: float = 420) -> str:
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        state = run_state(run_id)
        if state in ("success", "failed"):
            shown = "  ".join(f"{name}={state_}/{tries}" for name, (state_, tries) in
                              sorted(tasks(run_id).items(), key=lambda item: TASKS.index(item[0])))
            say(f"  run {state}:  {shown}   (state/tries)")
            return state
        time.sleep(3)
    raise SystemExit(f"{run_id} did not finish within {limit}s")


def wait_for_task(run_id: str, task_id: str, state: str, limit: float = 180) -> None:
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if tasks(run_id).get(task_id, ("", 0))[0] == state:
            return
        time.sleep(1)
    raise SystemExit(f"{task_id} of {run_id} never became {state}")


def xcoms(run_id: str) -> dict[str, dict]:
    """Every XCom of the run, by task. Fails if a task wrote any key but ``reference``."""
    found = {}
    for task_id in TASKS:
        listed = api("GET", f"/api/v2/dags/{DAG}/dagRuns/{run_id}/taskInstances/{task_id}/xcomEntries")[1]
        for entry in listed.get("xcom_entries", []):
            if entry["key"] != "reference":
                raise SystemExit(f"{task_id} left an XCom called {entry['key']}")
            value = api("GET", f"/api/v2/dags/{DAG}/dagRuns/{run_id}/taskInstances/{task_id}/xcomEntries/reference")[1]
            value = value.get("value")
            found[task_id] = json.loads(value) if isinstance(value, str) else value
    return found


# ── the volume, the command line and the stand-in ────────────────────────────


def read_file(path: str) -> str:
    return compose("exec", "-T", "airflow-scheduler", "cat", path).stdout


def summary(run_id: str) -> dict:
    return json.loads(read_file(xcoms(run_id)["run_summary"]["artifacts"]["summary"]))


def cli(*args: str) -> subprocess.CompletedProcess:
    return compose("run", "--rm", "-T", "cli", *args, "--config", CONFIG, ok=tuple(range(0, 256)))


_STANDIN = """
import json, sys, urllib.request
sys.path.insert(0, "/opt/clio-research/tests")
from clio_research.config import _from_env_file
from pathlib import Path
key = _from_env_file(Path("/opt/clio-research/config/.env"))
order = json.loads(sys.stdin.readline() or "null")
request = urllib.request.Request("http://127.0.0.1:8473/__standin/" + ("state" if order is None else "control"),
                                 method="GET" if order is None else "POST",
                                 data=None if order is None else json.dumps(order).encode())
request.add_header("Authorization", "Bearer " + key)
print(urllib.request.urlopen(request, timeout=10).read().decode())
"""


def standin(order: dict | None = None) -> dict:
    """The stand-in's counts, or (with an order) a change to how it behaves."""
    done = compose("exec", "-T", "standin-clio", "python", "-c", _STANDIN, stdin=json.dumps(order) + "\n")
    return json.loads(done.stdout)


def counts() -> tuple[int, int]:
    state = standin()
    return len(state["uploads"]), state["asks"]


def edit(name: str, line: str) -> None:
    path = WORK / "sources" / name
    path.write_text(path.read_text(encoding="utf-8").rstrip("\n") + f"\n\n{line}\n", encoding="utf-8", newline="\n")
    say(f"  edited {name}")


# ── the steps ────────────────────────────────────────────────────────────────


def first() -> None:
    say("\n[first] a manually triggered run, from three files to a cited draft")
    check(api("GET", f"/api/v2/dags/{DAG}", auth=False)[0] == 401, "the API refuses a request with no login")
    check(api("PATCH", f"/api/v2/dags/{DAG}", {"is_paused": False})[0] == 200, "the DAG is unpaused by a logged-in person")
    run_id = trigger("first")
    check(wait(run_id) == "success", "the DAG run succeeded")
    check(tasks(run_id) == {name: ("success", 1) for name in TASKS}, "six tasks, each succeeded on its first try")
    used = pools(run_id)
    check({name for name, pool in used.items() if pool == "clio_api"} ==
          {"preflight", "ingest_and_wait", "verify_retrieval", "draft_briefing"},
          "the four tasks that call Clio ran in the one-slot pool clio_api")
    details = api("GET", f"/api/v2/dags/{DAG}/details")[1]
    check(details.get("timetable_summary") in (None, "None") and details.get("max_active_runs") == 1
          and details.get("catchup") is False,
          "Airflow's own record of the DAG: no schedule, no catch-up, one active run")
    told = summary(run_id)
    check(told["status"] == "succeeded" and told["counts"] == {"verified": 3}, "summary: succeeded, three sources verified")
    check(told["briefing"]["status"] == "complete" and told["retrieval"]["status"] == "met",
          "summary: retrieval check met, briefing complete")
    references = xcoms(run_id)
    check(set(references) == set(TASKS) and len({r["run_id"] for r in references.values()}) == 1,
          "each task left one XCom, all naming the same run of the package")
    flat = json.dumps(references)
    check(all(set(r) == {"run_id", "stage", "status", "artifacts"} for r in references.values()),
          "an XCom holds a run id, a stage, a status and paths, and nothing else")
    check(SOURCE_MARKER not in flat and MODEL_WORDS not in flat and _key() not in flat,
          "no source text, none of the model's words and no key in any XCom")
    artifacts = references["run_summary"]["artifacts"]
    check(sorted(artifacts) == ["briefing", "retrieval", "summary"], "the summary's XCom points at three files")
    check("[Source 1]" in read_file(artifacts["briefing"].replace("briefing.json", "briefing.md")),
          "the briefing draft is on the volume and carries citations")
    state = standin()
    check(len(state["uploads"]) == 3 and state["asks"] == 2 and set(state["ask_scopes"]) == {3},
          "stand-in saw three uploads and two questions, each limited to the three proven documents")
    check(not any("briefing" in name for name in state["uploads"]), "no briefing was uploaded to the collection")


def unchanged() -> None:
    say("\n[unchanged] the same folder again")
    before = counts()
    run_id = trigger("unchanged")
    check(wait(run_id) == "success", "the DAG run succeeded")
    check(summary(run_id)["status"] == "no_change", "summary: no_change")
    check(counts() == before, "nothing was uploaded and no question was put")


def retry() -> None:
    say("\n[retry] the briefing stage fails in passing; only it is tried again")
    before = counts()
    # The briefing checks its documents are still listed before it asks anything. That listing is
    # the second GET .../documents of a run with nothing new: let one through, fail the next two
    # (the client's own two tries), so the stage fails and Airflow's later retry finds Clio well.
    standin({"fail_next": [{"method": "GET", "ending": "/documents", "status": 503, "times": 2, "after": 1}]})
    run_id = trigger("retry", regenerate=True)
    check(wait(run_id) == "success", "the DAG run succeeded in the end")
    seen = tasks(run_id)
    check(seen["draft_briefing"] == ("success", 2), "draft_briefing took two tries")
    check(all(seen[name] == ("success", 1) for name in TASKS if name != "draft_briefing"),
          "every other task ran exactly once: nothing upstream was run again")
    after = counts()
    check(after[0] == before[0], "no upload was repeated")
    check(after[1] == before[1] + 2, "the two questions were put once each, after the retry")


def failure() -> None:
    say("\n[failure] a definite refusal at the first stage")
    standin({"can_write": False})
    try:
        run_id = trigger("failure")
        check(wait(run_id) == "failed", "the DAG run failed")
        seen = tasks(run_id)
        check(seen["preflight"] == ("failed", 1), "preflight failed and was not tried again (a retry could not help)")
        check(all(seen[name][0] == "upstream_failed" for name in STAGES[1:]), "the later stages did not run")
        check(seen["run_summary"][0] == "failed", "run_summary ran, and fails the run")
        told = summary(run_id)
        check(told["status"] == "failed" and "read-only" in told["stages"][0]["detail"]["message"],
              "the summary on the volume says failed, and why")
    finally:
        standin({"can_write": True})


def deadline() -> None:
    say("\n[deadline] a job outlives the stage's own deadline; the command line is refused meanwhile")
    before = counts()
    edit("travel-policy.md", "First-class rail fares need approval in writing.")
    standin({"behaviour": {"travel-policy": "never_finish"}})
    run_id = trigger("deadline")
    wait_for_task(run_id, "ingest_and_wait", "running")
    refused = cli("run")
    check(refused.returncode == 5, f"`clio-research run` in another container was refused (exit {refused.returncode})")
    check(cli("status").returncode == 0, "`clio-research status` still answers while the run is under way")
    check(wait(run_id) == "failed", "the DAG run failed")
    seen = tasks(run_id)
    check(seen["ingest_and_wait"] == ("success", 1) and seen["draft_briefing"][0] == "skipped"
          and seen["run_summary"][0] == "failed", "ingest ended at its own deadline, the briefing was skipped, the summary failed the run")
    told = summary(run_id)
    waiting = [s for s in told["sources"] if s["state"] == "ingest_timeout"]
    check(told["status"] == "incomplete" and len(waiting) == 1 and waiting[0]["job_id"],
          f"summary: incomplete, with the job id kept ({waiting[0]['job_id'] if waiting else '?'})")
    check(counts()[0] == before[0] + 1, "one upload was sent for the edited file")
    job = str(waiting[0]["job_id"])
    check(standin()["jobs"][job] != "completed", "the job is still running on the server: it was not cancelled")

    say("  the job is allowed to finish; the DAG is triggered again")
    standin({"behaviour": {"travel-policy": "index"}})
    again = trigger("resume")
    check(wait(again) == "success", "the next DAG run succeeded")
    told = summary(again)
    resumed = [s for s in told["sources"] if s["source_id"] == "local:travel-policy.md"][0]
    check(resumed["state"] == "verified" and str(resumed["job_id"]) == job, "the same job was picked up and its document verified")
    check(counts()[0] == before[0] + 1, "nothing was uploaded a second time")


def clear() -> None:
    say("\n[clear] tasks of a finished run are cleared after a file was edited")
    run_id = trigger("clear")
    check(wait(run_id) == "success", "a run to clear: succeeded")
    first_summary, before = summary(run_id), counts()
    edit("expenses.md", "Receipts are kept for two years.")
    status, _ = api("POST", f"/api/v2/dags/{DAG}/clearTaskInstances", {
        "dry_run": False, "dag_run_id": run_id, "task_ids": ["snapshot_inputs"], "include_downstream": True,
        "only_failed": False, "reset_dag_runs": True})
    check(status == 200, "snapshot_inputs and everything after it were cleared through the API")
    time.sleep(5)
    check(wait(run_id) == "success", "the cleared run succeeded again")
    told = summary(run_id)
    check(told["run_id"] == first_summary["run_id"] and told["snapshot_id"] == first_summary["snapshot_id"],
          "the same run of the package, bound to the same snapshot")
    check(counts() == before, "the edit made since was not picked up: nothing uploaded, nothing asked")
    fresh = trigger("after-clear")
    check(wait(fresh) == "success", "a new trigger succeeded")
    check(counts()[0] == before[0] + 1, "the new run took the edit: one upload")


_HOLD = ("import sys; from clio_research.lock import RunLock; "
         "lock = RunLock('/opt/clio-research/state/run.lock'); lock.acquire(); print('held', flush=True); "
         "sys.stdin.readline()")      # holds the lock until it is sent a line


def _holder() -> subprocess.Popen:
    holder = subprocess.Popen([*COMPOSE, "run", "--rm", "-T", "--entrypoint", "python", "cli", "-c", _HOLD],
                              cwd=HERE, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    check(holder.stdout.readline().strip() == "held", "a second container holds the run lock")
    return holder


def _let_go(holder: subprocess.Popen) -> None:
    try:
        holder.stdin.write("\n")
        holder.stdin.close()
    except OSError:
        pass
    holder.wait(timeout=60)


def lock() -> None:
    say("\n[lock] another container holds the run lock when the DAG starts")
    before = counts()
    holder = _holder()
    try:
        run_id = trigger("lock")
        wait_for_task(run_id, "preflight", "up_for_retry")
        say("  preflight was refused the lock and is waiting for its one retry; the lock is now let go")
    finally:
        _let_go(holder)
    check(wait(run_id) == "success", "the DAG run succeeded once the lock was free")
    check(tasks(run_id)["preflight"] == ("success", 2), "preflight passed on Airflow's one retry")
    check(counts() == before, "nothing was sent to the stand-in because of the wait")

    say("  and when the lock is held through both tries")
    holder = _holder()
    try:
        run_id = trigger("locked-out")
        wait_for_task(run_id, "preflight", "failed", limit=240)
        seen = tasks(run_id)
        check(seen["preflight"] == ("failed", 2), "preflight failed after its two tries: the retries are bounded")
    finally:
        _let_go(holder)
    check(wait(run_id) == "failed", "the DAG run failed")
    check(counts() == before, "nothing was sent to the stand-in")
    check(json.loads(cli("status").stdout)["runs"][0]["status"] != "running", "no run of the package was left open")


def queue() -> None:
    say("\n[queue] a second trigger while a run is under way")
    before = counts()
    holder = _holder()                       # keeps the first run busy: its first task waits for a retry
    try:
        one = trigger("queue-one")
        wait_for_task(one, "preflight", "up_for_retry")
        two = trigger("queue-two")
        time.sleep(8)                        # several scheduler loops
        check(run_state(one) == "running" and run_state(two) == "queued",
              "the second DAG run is queued while the first is running")
        check(tasks(two) == {} or all(state in ("None", "scheduled", "queued") for state, _ in tasks(two).values()),
              "none of the second run's tasks has started")
    finally:
        _let_go(holder)
    check(wait(one) == "success", "the first run finished")
    check(wait(two) == "success", "then the second ran, and finished")
    check(run_times(two)[0] >= run_times(one)[1] != "", "the second started only after the first had ended")
    check(counts() == before, "neither sent anything: nothing had changed")


def outside() -> None:
    say("\n[outside] a task fails without its stage ever running, in a run the ledger calls a success")
    run_id = trigger("outside")
    check(wait(run_id) == "success", "a run to work on: succeeded")
    before = counts()
    holder = _holder()
    try:
        status, _ = api("POST", f"/api/v2/dags/{DAG}/clearTaskInstances", {
            "dry_run": False, "dag_run_id": run_id, "task_ids": ["draft_briefing"], "include_downstream": True,
            "only_failed": False, "reset_dag_runs": True})
        check(status == 200, "draft_briefing and run_summary were cleared while another container holds the lock")
        wait_for_task(run_id, "draft_briefing", "failed", limit=240)
    finally:
        _let_go(holder)
    check(wait(run_id) == "failed", "the DAG run is failed")
    seen = tasks(run_id)
    check(seen["draft_briefing"][0] == "failed" and seen["run_summary"][0] == "failed",
          "run_summary failed the run because a stage's task had failed")
    told = json.loads(cli("status").stdout)["runs"][0]
    check(told["status"] in ("succeeded", "no_change"),
          f"the ledger itself still says {told['status']}: the failure was Airflow's to report, and it did")
    check(counts() == before, "nothing was sent to the stand-in")


def _with_ingest_limit(minutes: str | None) -> None:
    """Recreate the two services that parse the DAG, with Airflow's own limit on the ingest task changed."""
    env = None if minutes is None else {"CLIO_RESEARCH_INGEST_TIMEOUT_MINUTES": minutes}
    compose("up", "-d", "--wait", "airflow-scheduler", "airflow-dag-processor", env=env)


def backstop() -> None:
    say("\n[backstop] the ingest stage hangs past Airflow's own time limit and is killed")
    before = counts()
    edit("travel-policy.md", "Rail fares booked late are claimed at the price paid.")
    standin({"behaviour": {"travel-policy": "never_finish"}})
    _with_ingest_limit("0.15")           # nine seconds: shorter than the stage's own twenty
    say("  Airflow's limit on ingest_and_wait is now 9 s (the stage's own deadline is 20 s)")
    try:
        run_id = trigger("backstop")
        check(wait(run_id) == "failed", "the DAG run failed")
        seen = tasks(run_id)
        check(seen["ingest_and_wait"] == ("failed", 2), "ingest_and_wait was killed at the limit, tried once more, and killed again")
        check(seen["verify_retrieval"][0] == "upstream_failed" and seen["run_summary"][0] == "failed",
              "nothing downstream ran except run_summary, which fails the run")
        told = summary(run_id)
        held = [s for s in told["sources"] if s["source_id"] == "local:travel-policy.md"][0]
        check(told["status"] == "incomplete" and "ingest_and_wait" in told["stages_not_reported"],
              "summary: incomplete, and it says the ingest stage never reported")
        check(held["state"] == "submitted" and held["job_id"], f"the job id is still in the ledger ({held['job_id']})")
        check(counts()[0] == before[0] + 1, "one upload in all: the second try waited on the same job and sent nothing")
        check(standin()["jobs"][str(held["job_id"])] != "completed", "the job was not cancelled on the server")
    finally:
        _with_ingest_limit(None)
    say("  the limit is put back, the job is allowed to finish, and the DAG is triggered again")
    standin({"behaviour": {"travel-policy": "index"}})
    again = trigger("after-backstop")
    check(wait(again) == "success", "the next DAG run succeeded")
    resumed = [s for s in summary(again)["sources"] if s["source_id"] == "local:travel-policy.md"][0]
    check(resumed["state"] == "verified" and resumed["job_id"] == held["job_id"], "the same job was picked up and verified")
    check(counts()[0] == before[0] + 1, "nothing was uploaded a second time")


def restart() -> None:
    say("\n[restart] Airflow and its database are stopped and started")
    history = api("GET", f"/api/v2/dags/{DAG}/dagRuns?limit=100")[1].get("total_entries")
    ledger = json.loads(cli("status").stdout)
    compose("stop", "airflow-scheduler", "airflow-dag-processor", "airflow-apiserver", "postgres")
    compose("up", "-d", "--wait", "postgres", "airflow-apiserver", "airflow-scheduler", "airflow-dag-processor")
    global _token
    _token = None
    check(api("GET", f"/api/v2/dags/{DAG}/dagRuns?limit=100")[1].get("total_entries") == history,
          f"Airflow still has all {history} DAG runs")
    after = json.loads(cli("status").stdout)
    check(after["sources"] == ledger["sources"] and after["runs"] == ledger["runs"], "the ledger on its volume is unchanged")
    before = counts()
    run_id = trigger("after-restart")
    check(wait(run_id) == "success" and summary(run_id)["status"] == "no_change", "a run after the restart: no_change")
    check(counts() == before, "nothing was sent again")


_SCAN = r"""
import pathlib, subprocess, sys
needles = [line for line in sys.stdin.read().splitlines() if line]
hits = {}
for root in sys.argv[1:]:
    for path in pathlib.Path(root).rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            for index, needle in enumerate(needles):
                if needle.encode() in data:
                    hits.setdefault(index, []).append(str(path))
print(__import__("json").dumps({"files": sum(1 for r in sys.argv[1:] for p in pathlib.Path(r).rglob("*") if p.is_file()),
                                "hits": hits}))
"""


def _key() -> str:
    return _env(WORK / "config" / ".env")["CLIO_RESEARCH_APP_KEY"]


def leaks() -> None:
    say("\n[leaks] the key, source text and the model's words, looked for where they must not be")
    names = ["the stand-in's app key", "the sample source's marker", "the model's words"]
    needles = [_key(), SOURCE_MARKER, MODEL_WORDS]
    feed = "\n".join(needles) + "\n"

    # First that the search can find anything at all: a line every run logs must turn up.
    known = json.loads(compose("exec", "-T", "airflow-scheduler", "python", "-c", _SCAN, "/opt/airflow/logs",
                               stdin="stage ingest_and_wait: ok\n").stdout)
    check(bool(known["hits"]), "the search does find a line that is known to be in the task logs")
    logs = json.loads(compose("exec", "-T", "airflow-scheduler", "python", "-c", _SCAN, "/opt/airflow/logs",
                              stdin=feed).stdout)
    check(logs["files"] > 0 and not logs["hits"], f"none of the three in {logs['files']} task and service log files")

    dump = compose("exec", "-T", "postgres", "pg_dump", "-U", "airflow", "-d", "airflow", "--data-only", "--inserts").stdout
    check(len(dump) > 10000 and "manual__first" in dump and "briefing.json" in dump,
          f"Airflow's whole metadata database was dumped ({len(dump):,} characters) and holds the runs and their XComs")
    for name, needle in zip(names, needles):
        check(needle not in dump, f"{name}: nowhere in the metadata database (XCom, runs, logs, rendered fields)")

    printed = "".join(compose("logs", "--no-color", service).stdout for service in
                      ("airflow-scheduler", "airflow-apiserver", "airflow-dag-processor", "airflow-init", "standin-clio"))
    check(len(printed) > 1000, f"the containers' own output was read ({len(printed):,} characters)")
    for name, needle in zip(names, needles):
        check(needle not in printed, f"{name}: not in any container's output")
    env = _env(WORK / "stack.env")
    for name in ("POSTGRES_PASSWORD", "AIRFLOW_ADMIN_PASSWORD", "AIRFLOW_JWT_SECRET", "AIRFLOW_FERNET_KEY",
                 "AIRFLOW_API_SECRET_KEY"):
        check(env[name] not in printed, f"{name}: not in any container's output")

    inspected = subprocess.run(["docker", "inspect", "clio-research-airflow-standin-airflow-scheduler-1",
                                "clio-research-airflow-standin-airflow-apiserver-1"], capture_output=True, text=True).stdout
    check(_key() not in inspected and "CLIO_RESEARCH_APP_KEY" not in inspected,
          "the app key is not in any Airflow container's environment or configuration")

    state = json.loads(compose("exec", "-T", "airflow-scheduler", "python", "-c", _SCAN, "/opt/clio-research/state",
                               stdin=_key() + "\n").stdout)
    check(state["files"] > 0 and not state["hits"], f"the key is in none of the {state['files']} files of the state volume")


def empty() -> None:
    say("\n[empty] an empty file, and a file Clio indexes as nothing")
    before = counts()
    (WORK / "sources" / "empty.md").write_bytes(b"")
    (WORK / "sources" / "blank.txt").write_text("Blank (sample)\n\nA made-up file the stand-in is told to index "
                                                "as nothing.\n", encoding="utf-8", newline="\n")
    standin({"behaviour": {"blank": "absent"}})
    try:
        run_id = trigger("empty")
        check(wait(run_id) == "failed", "the DAG run failed: a run with an unproven source is never green")
        seen = tasks(run_id)
        check(seen["ingest_and_wait"] == ("success", 1) and seen["draft_briefing"][0] == "skipped"
              and seen["run_summary"][0] == "failed",
              "ingest did its part, the briefing was skipped, and run_summary fails the run")
        told = summary(run_id)
        states = {s["source_id"]: s["state"] for s in told["sources"]}
        check(told["status"] == "incomplete" and states.get("local:empty.md") == "empty_local"
              and states.get("local:blank.txt") == "absent_after_index",
              "summary: incomplete; the empty file is empty_local, the other absent_after_index")
        after = counts()
        check(after == (before[0] + 1, before[1]),
              "one upload (the file with text in it); the empty file was never sent; no question was put")
    finally:
        (WORK / "sources" / "empty.md").unlink()
        (WORK / "sources" / "blank.txt").unlink()
        standin({"behaviour": {"blank": "index"}})
    run_id = trigger("after-empty")
    check(wait(run_id) == "success", "with the two files taken away the next run is green again")


def transient() -> None:
    say("\n[transient] reads fail in passing, inside the client's own tries; no task is tried again")
    edit("expenses.md", "Mileage is repaid at a flat rate. (transient)")
    before = standin()
    standin({"fail_next": [{"method": "GET", "ending": ending, "status": 503, "times": 1}
                           for ending in ("/me", "/documents", "/text")]})
    run_id = trigger("transient")
    check(wait(run_id) == "success", "the DAG run succeeded")
    check(tasks(run_id) == {name: ("success", 1) for name in TASKS}, "every task succeeded on its first try")
    after = standin()
    check(after["requests"]["GET /me"] - before["requests"]["GET /me"] == 2,
          "the refused read was sent again by the client (two GET /me for one preflight)")
    check(len(after["uploads"]) == len(before["uploads"]) + 1, "one upload, sent once")
    check(summary(run_id)["status"] == "succeeded", "summary: succeeded")


def ambiguous() -> None:
    say("\n[ambiguous] the stand-in takes an upload and never answers")
    edit("travel-policy.md", "Night trains need approval. (ambiguous)")
    before = counts()
    standin({"behaviour": {"travel-policy": "drop"}})
    try:
        run_id = trigger("ambiguous")
        check(wait(run_id) == "failed", "the DAG run failed")
        seen = tasks(run_id)
        check(seen["ingest_and_wait"] == ("success", 1) and seen["run_summary"][0] == "failed",
              "ingest_and_wait was not tried again: sending twice is the one thing it must not do")
        told = summary(run_id)
        states = {s["source_id"]: s["state"] for s in told["sources"]}
        check(told["status"] == "needs_reconciliation" and states["local:travel-policy.md"] == "needs_reconciliation",
              "summary: needs_reconciliation, for that one source")
        check(counts()[0] == before[0] + 1, "the stand-in received the upload once")
    finally:
        standin({"behaviour": {"travel-policy": "index"}, "finish_all_jobs": True})
    say("  the job finishes on the server; the DAG is triggered again")
    run_id = trigger("after-ambiguous")
    check(wait(run_id) == "success", "the next DAG run succeeded")
    told = summary(run_id)
    states = {s["source_id"]: s["state"] for s in told["sources"]}
    check(states["local:travel-policy.md"] == "verified", "the document was found in the listing and proven")
    check(counts()[0] == before[0] + 1, "nothing was uploaded a second time")


def citation() -> None:
    say("\n[citation] an answer comes back citing a document from outside the approved set")
    standin({"seed": {"stranger.md": "Stranger (sample)\n\nA made-up document nobody approved. The rail fare "
                                     "limit is nine hundred euros.\n"},
             "ask_rules": {"rail": "out_of_scope"}})
    try:
        run_id = trigger("citation", regenerate=True)
        check(wait(run_id) == "failed", "the DAG run failed")
        seen = tasks(run_id)
        check(seen["draft_briefing"] == ("success", 1) and seen["run_summary"][0] == "failed",
              "draft_briefing was not tried again (asking again would cost again); run_summary fails the run")
        told = summary(run_id)
        briefing = told["briefing"]
        check(told["status"] == "incomplete" and briefing["status"] == "rejected"
              and briefing["reason"] == "citation_out_of_scope", "summary: incomplete; the draft was rejected by name")
        check("path" not in briefing and "briefing" not in xcoms(run_id)["run_summary"]["artifacts"],
              "no finished briefing exists for this run, and no XCom points at one")
        kept = read_file(briefing["diagnostic"] + "/INCOMPLETE-briefing.md")
        check(kept.startswith("# INCOMPLETE DRAFT") and "Do not circulate" in kept,
              "what was received is kept apart, headed INCOMPLETE DRAFT")
        check(MODEL_WORDS not in json.dumps(xcoms(run_id)), "none of the rejected answer is in any XCom")
    finally:
        standin({"forget": ["stranger.md"], "ask_rules": {}})
    run_id = trigger("after-citation", regenerate=True)
    check(wait(run_id) == "success", "with the stranger gone, a regenerated draft is complete")


STEPS = {"first": first, "unchanged": unchanged, "retry": retry, "failure": failure, "deadline": deadline,
         "clear": clear, "lock": lock, "queue": queue, "outside": outside, "backstop": backstop,
         "empty": empty, "transient": transient, "ambiguous": ambiguous, "citation": citation,
         "restart": restart, "leaks": leaks}


def main() -> int:
    wanted = sys.argv[1:] or ["all"]
    if wanted == ["all"]:
        wanted = list(STEPS)
    unknown = [name for name in wanted if name not in STEPS]
    if unknown:
        print(f"unknown step(s): {', '.join(unknown)}. Steps: {', '.join(STEPS)}", file=sys.stderr)
        return 2
    say("Stand-in test stack: real Airflow, the stand-in server in place of Clio.")
    for name in wanted:
        STEPS[name]()
    say("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
