from pathlib import Path

from _audit import command
from playwright.sync_api import expect


def test_stale_coverage_is_labelled_and_its_csv_cannot_be_exported(page):
    page.route(
        "**/coverage?run=false",
        lambda route: route.fulfill(
            status=200,
            json={
                "report": {
                    "created": "2026-12-01T10:00:00Z",
                    "expected_profile": "observed",
                    "stale": True,
                    "findings": [],
                    "unavailable_destinations": ["Drive"],
                }
            },
        ),
    )
    command(page, "coverage-open")
    expect(page.locator("#coverage-note")).to_contain_text("This check is out of date")
    expect(page.locator("#coverage-note")).to_contain_text("Import storage unavailable: Drive.")
    expect(page.locator("#coverage-export-csv")).to_be_disabled()
    expect(page.locator("#coverage-export-json")).to_be_enabled()


def test_clock_migration_retains_choices_for_disconnected_sources(page):
    case = page.evaluate("state.openCase.id")
    written = []

    def save(route):
        written.append(route.request.post_data_json)
        route.fulfill(status=200, json={})

    page.route(f"**/api/cases/{case}/timeline/clock", save)
    choices = {
        "available.timeline": {"timezone": "UTC"},
        "offline.timeline": {"timezone": "Europe/Paris"},
    }
    remaining = page.evaluate(
        """async ({id, choices}) => {
      const key = `fireblade.timelineDates.${id}`;
      localStorage.setItem(key, JSON.stringify(choices));
      await migrateSourceClocks({id, analyses: [
        {recorded_path: "available.timeline", found: true},
        {recorded_path: "offline.timeline", found: false},
      ]});
      return JSON.parse(localStorage.getItem(key));
    }""",
        {"id": case, "choices": choices},
    )
    assert remaining == {"offline.timeline": choices["offline.timeline"]}
    assert [item["recorded_path"] for item in written] == ["available.timeline"]
    page.evaluate(
        """async id => {
      await migrateSourceClocks({id, analyses: [{recorded_path: "offline.timeline", found: true}]});
    }""",
        case,
    )
    assert [item["timezone"] for item in written] == ["UTC", "Europe/Paris"]
    assert (
        page.evaluate("id => localStorage.getItem(`fireblade.timelineDates.${id}`)", case) is None
    )


def test_grid_keeps_the_row_colour_under_frozen_columns_and_import_focus(page):
    css = Path(__file__).resolve().parents[2] / "src/fireblade/web/static/app.css"
    sample = page.context.browser.new_page()
    try:
        sample.set_content("""<button id="before">Before</button><input id="preview-server">
          <table id="grid"><tbody>
            <tr><td>First</td></tr>
            <tr style="background:rgb(200, 150, 100)"><td>Plain rule</td>
              <td class="pinned-left" style="left:10px">Frozen rule</td></tr>
            <tr class="tagged-row" style="--tag-row:rgb(100, 150, 200);--tag-text:black">
              <td>Quick tag</td><td class="pinned-right" style="right:10px">Frozen tag</td>
              <td style="background:rgb(70, 80, 90)">Explicit cell rule</td></tr>
          </tbody></table>""")
        sample.add_style_tag(path=css)
        samples = sample.locator("tbody tr:nth-child(n+2) td").evaluate_all(
            "cells => cells.map(cell => getComputedStyle(cell).backgroundColor)"
        )
        assert samples == ["rgb(200, 150, 100)"] * 2 + ["rgb(100, 150, 200)"] * 2 + [
            "rgb(70, 80, 90)"
        ]
        sample.locator("#before").focus()
        sample.keyboard.press("Tab")
        assert sample.locator("#preview-server").evaluate(
            "input => input.matches(':focus-visible') && getComputedStyle(input).outlineStyle === 'solid'"
        )
    finally:
        sample.close()
