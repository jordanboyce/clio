"""Configuration: what is accepted, and that a bad file names every problem."""

from __future__ import annotations

import pytest

from conftest import KEY, write_config


def test_a_complete_config_loads(tmp_path):
    from clio_research.config import load_config

    config = load_config(write_config(tmp_path, "http://127.0.0.1:9"))
    assert config.base_url == "http://127.0.0.1:9"
    assert config.collection_id == "col-test"
    assert config.source_root == (tmp_path / "sources").resolve()
    assert config.state_dir == (tmp_path / "state").resolve()
    assert config.extensions == (".pdf", ".md", ".txt")
    assert config.max_file_bytes == 50 * 1024 * 1024


def test_plain_http_is_refused_unless_the_host_is_listed(tmp_path):
    from clio_research.config import ConfigError, load_config

    with pytest.raises(ConfigError) as refused:
        load_config(write_config(tmp_path, "http://127.0.0.1:9", insecure_hosts=()))
    assert "allow_insecure_http_hosts" in str(refused.value)
    # https needs no listing.
    assert load_config(write_config(tmp_path, "https://clio.example", insecure_hosts=())).base_url == "https://clio.example"


@pytest.mark.parametrize("base_url, said", [
    ("ftp://clio.example", "http"),
    ("https://user:secret@clio.example", "credential"),
    ("https://clio.example/?token=abc", "query"),
    ("https://", "host"),
])
def test_an_address_that_could_leak_or_cannot_work_is_refused(tmp_path, base_url, said):
    from clio_research.config import ConfigError, load_config

    with pytest.raises(ConfigError) as refused:
        load_config(write_config(tmp_path, base_url))
    assert said in str(refused.value)


def test_every_problem_is_reported_at_once(tmp_path):
    from clio_research.config import ConfigError, load_config

    path = tmp_path / "bad.toml"
    path.write_text(
        '[clio]\nbase_url = "https://clio.example"\ncollection_id = ""\napp_key = "clio_app_x"\n'
        '[source]\nroot = "nowhere"\n[state]\ndir = "state"\n[limits]\nmax_file_mb = 0\n',
        encoding="utf-8",
    )
    with pytest.raises(ConfigError) as refused:
        load_config(path)
    problems = refused.value.problems
    assert any("collection_id" in p for p in problems)
    assert any("app_key" in p for p in problems)          # an unknown key, and a secret in a file
    assert any("source.root" in p for p in problems)
    assert any("max_file_mb" in p for p in problems)
    assert "clio_app_x" not in str(refused.value)         # a refused secret is not echoed


def test_the_state_folder_may_not_sit_inside_the_source_folder(tmp_path):
    from clio_research.config import ConfigError, load_config

    path = write_config(tmp_path, "https://clio.example")
    path.write_text(path.read_text(encoding="utf-8").replace('dir = "state"', 'dir = "sources/state"'), encoding="utf-8")
    with pytest.raises(ConfigError) as refused:
        load_config(path)
    assert "state.dir" in str(refused.value)


def test_the_example_config_is_one_this_tool_accepts(tmp_path):
    """As shipped, and again with every optional setting switched on, so the example cannot drift."""
    from conftest import PACKAGE_ROOT
    from clio_research.config import load_config

    example = (PACKAGE_ROOT / "config.example.toml").read_text(encoding="utf-8")
    (tmp_path / "sources").mkdir()
    path = tmp_path / "research.toml"

    path.write_text(example, encoding="utf-8")
    shipped = load_config(path)
    assert shipped.briefing.enabled is False and shipped.checks == () and shipped.allow_insecure_http_hosts == ()

    lines = example.splitlines()
    start = next(i for i, line in enumerate(lines) if "Optional: your own retrieval checks" in line)
    switched_on = lines[:start] + [
        line[2:] if line.startswith("# ") and (" = " in line or line.startswith("# [")) else line
        for line in lines[start:]
    ]
    path.write_text("\n".join(switched_on), encoding="utf-8")
    full = load_config(path)
    assert full.briefing.enabled is True and full.briefing.questions[0].id == "rail"
    assert full.briefing.depth == "quick" and full.briefing.max_ask_calls_per_run == 20
    assert full.checks[0].expect_source == "local:policy.md" and full.checks[0].mode == "auto"


def test_the_key_comes_from_the_environment_or_an_untracked_env_file(tmp_path):
    from clio_research.config import ConfigError, load_config, read_app_key

    config = load_config(write_config(tmp_path, "https://clio.example"))
    assert read_app_key(config, {"CLIO_RESEARCH_APP_KEY": KEY}) == KEY

    with pytest.raises(ConfigError) as missing:
        read_app_key(config, {})
    assert "CLIO_RESEARCH_APP_KEY" in str(missing.value)

    (tmp_path / ".env").write_text(f'# local only\nCLIO_RESEARCH_APP_KEY="{KEY}"\n', encoding="utf-8")
    assert read_app_key(config, {}) == KEY
    # The environment wins over the file.
    assert read_app_key(config, {"CLIO_RESEARCH_APP_KEY": "clio_app_other"}) == "clio_app_other"
