"""scripts/check_answer.py: the answer check from the command line, for the
"Catch Clio lying" challenge (docs/CHALLENGE.md). Its exit code is the
contract a challenger relies on: 1 when something is marked, 0 when the
answer passes, 2 on bad input."""

import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check_answer.py"
_spec = importlib.util.spec_from_file_location("check_answer_script", SCRIPT)
check_answer_script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_answer_script)

PASSAGE = "Field-team assignments must be returned within 10 working days. Form EQ-17 applies."


def _case(tmp_path, **case):
    path = tmp_path / "case.json"
    path.write_text(json.dumps(case), encoding="utf-8")
    return str(path)


def test_a_wrong_cited_figure_is_marked(tmp_path, capsys):
    case = _case(tmp_path, answer="Field teams have 12 working days [Source 1].", sources=[PASSAGE])
    assert check_answer_script.main([case]) == 1
    assert "not found in the cited passage: 12" in capsys.readouterr().out


def test_a_supported_answer_passes(tmp_path, capsys):
    case = _case(tmp_path, answer="Field teams have 10 working days on form EQ-17 [Source 1].", sources=[PASSAGE])
    assert check_answer_script.main([case]) == 0
    assert "Passed" in capsys.readouterr().out


def test_an_uncited_figure_in_no_passage_is_marked(tmp_path, capsys):
    case = _case(tmp_path, answer="The late fee is 25 dollars.", sources=[PASSAGE])
    assert check_answer_script.main([case, "--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["uncited_claims"][0]["missing"] == ["25"]


def test_context_backs_an_uncited_figure(tmp_path):
    case = _case(tmp_path, answer="You asked about 25 laptops.", sources=[PASSAGE],
                 context="How many of the 25 laptops are out?")
    assert check_answer_script.main([case]) == 0


def test_separate_files_work_like_a_case(tmp_path):
    (tmp_path / "a.txt").write_text("Use form EQ-19 [Source 1].", encoding="utf-8")
    (tmp_path / "s1.txt").write_text(PASSAGE, encoding="utf-8")
    argv = ["--answer", str(tmp_path / "a.txt"), "--source", str(tmp_path / "s1.txt")]
    assert check_answer_script.main(argv) == 1


def test_bad_input_exits_2(tmp_path, capsys):
    assert check_answer_script.main([]) == 2
    assert check_answer_script.main([_case(tmp_path, sources=[PASSAGE])]) == 2
    assert check_answer_script.main([_case(tmp_path, answer="x", sources=[1])]) == 2
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert check_answer_script.main([str(bad)]) == 2
