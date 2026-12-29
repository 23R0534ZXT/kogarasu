"""The update check: it compares versions, it caches, and it never says "up to date"
when it could not ask."""

from pathlib import Path

from fireblade.web import updates


def test_a_later_version_wins():
    assert updates.version_tuple("0.9.0") > updates.version_tuple("0.8.1")
    assert updates.version_tuple("0.10.0") > updates.version_tuple("0.9.9")
    assert updates.version_tuple("v0.8.1") == updates.version_tuple("0.8.1")
    assert updates.version_tuple("") == (0,)
    assert updates.version_tuple("nightly") == (0,)


def test_the_release_payload_is_reduced_to_what_a_banner_needs():
    release = updates.parse(
        {
            "tag_name": "v0.9.0",
            "html_url": "https://example/rel",
            "name": "Kagarasu 0.9.0 — x",
            "published_at": "2026-12-01T00:00:00Z",
        }
    )
    assert release["version"] == "0.9.0"
    assert release["url"] == "https://example/rel"
    assert release["name"].startswith("Kagarasu 0.9.0")


def test_the_answer_is_cached_and_a_failure_keeps_the_last_good_one(monkeypatch):
    monkeypatch.delenv("FIREBLADE_UPDATE_CHECK", raising=False)
    calls = []

    def fetch():
        calls.append("ok")
        return {"tag_name": "v0.9.0"}

    clock = [1000.0]
    checker = updates.Checker("0.8.1", "case", fetch=fetch, now=lambda: clock[0])
    first = checker.info()
    assert first["available"] is True and len(calls) == 1
    checker.info()
    assert len(calls) == 1, "the registry is not asked twice in six hours"

    clock[0] += updates.TTL + 1

    def broken():
        calls.append("ko")
        raise ValueError("no network")

    checker.fetch = broken
    answer = checker.info()
    assert answer["available"] is True, "a failed check keeps the last good answer"
    assert answer["error"] == "no network", "and says why, so nobody reads it as up to date"


def test_same_version_is_not_an_update(monkeypatch):
    monkeypatch.delenv("FIREBLADE_UPDATE_CHECK", raising=False)
    checker = updates.Checker("0.9.0", "host", fetch=lambda: {"tag_name": "v0.9.0"})
    info = checker.info()
    assert info["latest"] == "0.9.0"
    assert info["available"] is False


def test_the_command_names_the_editions_own_image():
    driver = updates.command("driver", "0.15.1")
    assert driver[0] == "docker pull ghcr.io/23r0534zxt/kogarasu-driver:0.15.1"
    assert any("kogarasu:0.15.1" in line for line in driver)
    case = updates.command("case", "0.15.1")
    assert case == ["docker pull ghcr.io/23r0534zxt/kogarasu:0.15.1"]
    assert "driver" in updates.guidance("case")


def test_host_update_matches_the_readme(monkeypatch):
    monkeypatch.setenv("FIREBLADE_UPDATE_CHECK", "on")
    readme = (Path(__file__).resolve().parents[2] / "README.md").read_text(encoding="utf-8")
    host_operations = readme.split("### Operate the container\n", 1)[1]
    documented_command = host_operations.split("```bash\n", 1)[1].split("\n```", 1)[0]
    checker = updates.Checker("0.15.0", "host", fetch=lambda: {"tag_name": "v0.15.1"})
    info = checker.info()
    assert info["available"] is True
    assert info["command"] == [documented_command]
    assert "Press Enter" in info["note"]


def test_the_check_can_be_switched_off_and_then_asks_nobody(monkeypatch):
    monkeypatch.setenv("FIREBLADE_UPDATE_CHECK", "off")
    asked = []
    checker = updates.Checker(
        "0.8.1", "host", fetch=lambda: asked.append(1) or {"tag_name": "v9.0.0"}
    )
    answer = checker.info()
    assert answer["disabled"] is True and answer["available"] is False and answer["command"] == []
    assert asked == [], "no request leaves the machine"
