"""The repair benchmark (evals/repair_eval.py) measures something only if every project works before it is broken, and
fails afterwards. No AI calls here."""
import pytest

from agent import checks
from evals import dataset as D
from evals import repair_eval as R

CASES = {c["id"]: c for c in D.load_cases()}


@pytest.mark.parametrize("case_id", sorted({f[1] for f in R.FAULTS}))
def test_the_project_works_and_the_checks_find_nothing_in_it(case_id):
    files = R.working_project(CASES[case_id])
    assert R.failures(CASES[case_id], files)[0] == []
    assert checks.find_problems(files, list(files), new_project=True) == []


def test_dropping_the_link_to_a_missing_stylesheet_is_not_a_repair():
    """Live on 2026-12-27: the repair deleted the line, every check passed, and the page had lost its styling."""
    files = R.working_project(CASES[R.COUNTER])
    files["index.html"] = files["index.html"].replace('  <link rel="stylesheet" href="style.css">\n', "")
    assert R.failures(CASES[R.COUNTER], files)[0] == ["index.html no longer loads style.css"]


@pytest.mark.parametrize("fault", R.FAULTS, ids=lambda f: f[0].replace(" ", "-"))
def test_the_fault_breaks_it_and_the_checks_see_it(fault):
    files = R.broken_project(fault, CASES)
    assert R.failures(CASES[fault[1]], files)[0] != []
    assert checks.find_problems(files, list(files), new_project=True) != []
