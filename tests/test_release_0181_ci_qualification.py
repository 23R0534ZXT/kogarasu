import xml.etree.ElementTree as ET

import pytest

from scripts.qualification.release_0181 import expected_nodes, verify_junit

EXPECTED = ["tests/core/test_example.py::test_first", "tests/core/test_example.py::test_second"]


def write_result(tmp_path, names, outcome=None):
    suite = ET.Element("testsuite")
    for name in names:
        case = ET.SubElement(suite, "testcase", classname="tests.core.test_example", name=name)
        if outcome:
            ET.SubElement(case, outcome, message="Capability unavailable or failed")
    path = tmp_path / "tests.xml"
    ET.ElementTree(suite).write(path)
    return path


def test_remaining_manifest_selects_exact_distinct_platform_cases():
    assert len(set(expected_nodes("windows"))) == 19
    assert len(set(expected_nodes("kernel"))) == 1


def test_junit_accepts_each_requested_success_once(tmp_path):
    result = verify_junit(write_result(tmp_path, ["test_first", "test_second"]), EXPECTED)
    assert [row["status"] for row in result] == ["passed", "passed"]


@pytest.mark.parametrize("outcome", ["skipped", "failure", "error"])
def test_junit_rejects_non_success_even_if_pytest_would_exit_zero(tmp_path, outcome):
    with pytest.raises(ValueError, match="unsuccessful"):
        verify_junit(write_result(tmp_path, ["test_first", "test_second"], outcome), EXPECTED)


@pytest.mark.parametrize(
    ("names", "reason"),
    [
        (["test_first"], "missing"),
        (["test_first", "test_first", "test_second"], "duplicates"),
        (["test_first", "test_second", "test_unrequested"], "extra"),
    ],
)
def test_junit_rejects_incomplete_duplicated_or_wrong_selection(tmp_path, names, reason):
    with pytest.raises(ValueError, match=reason):
        verify_junit(write_result(tmp_path, names), EXPECTED)
