"""Analyst gestures on source rows, individual cells and workspace panels."""

from _audit import cell, select
from playwright.sync_api import expect


def _native_clipboard(page, text):
    """Measure the browser/OS transport without using the app's copy command."""
    return page.evaluate(
        """async text => {
          await navigator.clipboard.writeText(text);
          const native = await navigator.clipboard.readText();
          await navigator.clipboard.writeText("");
          return native;
        }""",
        text,
    )


def test_cell_range_and_noncontiguous_copy(page):
    # Keep row selection (and its actions) available through the row number.
    select(page, 0, 2)
    expect(page.locator("#body tr.sel")).to_have_count(2)

    cell(page, 0, 1).click()
    cell(page, 1, 2).click(modifiers=["Shift"])
    expect(page.locator("#body td.cell-selected")).to_have_count(4)
    cell(page, 0, 2).click(modifiers=["Control", "Alt"])
    expect(page.locator("#body td.cell-selected")).to_have_count(3)
    cell(page, 2, 2).click(modifiers=["Control", "Alt"])
    expect(page.locator("#body td.cell-selected")).to_have_count(4)
    expected = [
        [cell(page, 0, 1).inner_text(), ""],
        [cell(page, 1, 1).inner_text(), cell(page, 1, 2).inner_text()],
        ["", cell(page, 2, 2).inner_text()],
    ]
    expected_clipboard = _native_clipboard(page, "\n".join("\t".join(row) for row in expected))
    page.keyboard.press("Control+c")
    page.wait_for_function(
        "document.querySelector('#status').textContent.includes('4 cell(s) copied')"
    )
    assert page.evaluate("navigator.clipboard.readText()") == expected_clipboard
    page.evaluate("navigator.clipboard.writeText('')")
    cell(page, 1, 2).click(button="right")
    page.locator('#row-menu [data-act="copy-cells"]').click()
    expect(page.locator("#body td.cell-selected")).to_have_count(4)
    assert page.evaluate("navigator.clipboard.readText()") == expected_clipboard


def test_cell_context_menu_and_control_click_select_entire_rows(page):
    first = cell(page, 0, 1)
    first.click()
    expect(page.locator("#body td.cell-selected")).to_have_count(1)
    first.click(button="right")
    page.get_by_role("button", name="Select entire row", exact=True).click()
    expect(page.locator("#body td.cell-selected")).to_have_count(0)
    expect(first.locator("..")).to_have_class("sel")
    expect(cell(page, 0, 2)).to_have_css("background-color", "rgb(204, 232, 255)")

    second = cell(page, 1, 2)
    second.click(modifiers=["Control"])
    expect(page.locator("#body tr.sel")).to_have_count(2)
    expect(second.locator("..")).to_have_class("sel")
    first.click(modifiers=["Control"])
    expect(page.locator("#body tr.sel")).to_have_count(1)
    expect(second.locator("..")).to_have_class("sel")
    expect(page.locator("#body .quick-mark, #body .cb.marked")).to_have_count(0)
    page.keyboard.press("Control+c")
    expect(page.locator("#status")).to_contain_text("1 row(s) copied as a table")


def test_mark_modifiers_select_rows_without_marking_the_range(page):
    marks = page.locator("#body tr[data-row] .markcell .cb")
    marks.nth(0).click()
    expect(marks.nth(0)).to_have_text("H")
    marks.nth(3).click(modifiers=["Shift"])
    expect(page.locator("#body tr.sel")).to_have_count(4)
    marks.nth(1).click(modifiers=["Control"])
    expect(page.locator("#body tr.sel")).to_have_count(3)
    expect(page.locator("#body .quick-mark")).to_have_count(1)
    expect(page.locator("#body .cb.marked")).to_have_count(0)

    marks.nth(3).click()
    dialog = page.get_by_role("dialog", name="Tag 3 selected rows")
    dialog.get_by_role("button", name="M · Medium").click()
    expect(page.locator("#body tr.sel .quick-mark")).to_have_text(["M", "M", "M"])
    expect(marks.nth(1)).to_have_text("")
    expect(page.locator("#body .cb.marked")).to_have_count(0)

    marks.nth(0).click()
    dialog.get_by_role("button", name="Clear quick tag").click()
    expect(page.locator("#body .quick-mark")).to_have_count(0)
    expect(page.locator("#body tr.sel")).to_have_count(3)


def test_row_arrow_selects_only_and_supports_the_keyboard(page):
    arrows = page.locator("#body tr[data-row] [data-row-select]")
    arrows.first.press("Space")
    expect(arrows.first).to_have_attribute("aria-pressed", "true")
    expect(cell(page, 0, 0)).to_have_css("background-color", "rgb(204, 232, 255)")
    arrows.nth(2).click(modifiers=["Shift"])
    expect(page.locator("#body tr.sel")).to_have_count(3)
    arrows.nth(1).click(modifiers=["Control"])
    expect(arrows.nth(1)).to_have_attribute("aria-pressed", "false")
    expect(page.locator("#body tr.sel")).to_have_count(2)
    expect(page.locator("#body .quick-mark, #body .cb.marked")).to_have_count(0)
    cell(page, 0, 0).click()
    expect(arrows.first).to_have_attribute("aria-pressed", "false")


def test_wrap_scope_context_overrides_and_reload(server):
    from _browser import browser_page
    from conftest import make_case

    name = "Wrapped grid settings"
    value = "C:/" + "longpathsegment" * 32
    make_case(server, name, f"Path,Detail,Origin\n{value},first row,A\n{value},second row,B\n")
    with browser_page(server[0], name) as page:
        path, other_path, detail = cell(page, 0, 0), cell(page, 1, 0), cell(page, 0, 1)
        origin = cell(page, 0, 2)
        height = path.bounding_box()["height"]
        header = page.get_by_role("button", name="Sort by Path", exact=True)
        header.click(button="right")
        page.get_by_role("button", name="Wrap this column", exact=True).click()
        expect(path).to_have_css("white-space", "pre-wrap")
        expect(other_path).to_have_css("white-space", "pre-wrap")
        expect(detail).to_have_css("white-space", "nowrap")
        assert path.bounding_box()["height"] > height
        assert path.text_content() == value

        path.click(button="right")
        page.get_by_role("button", name="Unwrap this cell", exact=True).click()
        expect(path).to_have_css("white-space", "nowrap")
        expect(other_path).to_have_css("white-space", "pre-wrap")

        page.get_by_role("button", name="Wrap text…").click()
        dialog = page.get_by_role("dialog", name="Wrap text")
        expect(dialog.get_by_label("Column", exact=True)).to_be_hidden()
        dialog.get_by_label("Apply to").select_option("column")
        dialog.get_by_label("Column", exact=True).select_option(label="Detail")
        dialog.get_by_label("Text wrapping").select_option("true")
        dialog.get_by_role("button", name="Apply", exact=True).click()
        expect(detail).to_have_css("white-space", "pre-wrap")
        expect(path).to_have_css("white-space", "nowrap")
        expect(origin).to_have_css("white-space", "nowrap")

        page.get_by_role("button", name="Wrap text…").click()
        dialog.get_by_label("Apply to").select_option("case")
        dialog.get_by_label("Text wrapping").select_option("true")
        dialog.get_by_role("button", name="Apply", exact=True).click()
        expect(detail).to_have_css("white-space", "pre-wrap")
        expect(path).to_have_css("white-space", "nowrap")
        expect(origin).to_have_css("white-space", "pre-wrap")

        page.get_by_role("button", name="Wrap text…").click()
        dialog.get_by_label("Text wrapping").select_option("false")
        dialog.get_by_role("button", name="Apply", exact=True).click()
        expect(origin).to_have_css("white-space", "nowrap")
        expect(detail).to_have_css("white-space", "pre-wrap")
        page.get_by_role("button", name="Wrap text…").click()
        dialog.get_by_label("Text wrapping").select_option("inherit")
        dialog.get_by_role("button", name="Apply", exact=True).click()
        expect(origin).to_have_css("white-space", "pre-wrap")

        page.reload()
        page.get_by_role("tab", name="Cases", exact=True).click()
        page.get_by_role("cell", name=name, exact=True).dblclick()
        expect(path).to_have_css("white-space", "nowrap")
        expect(other_path).to_have_css("white-space", "pre-wrap")
        expect(detail).to_have_css("white-space", "pre-wrap")
        path.click()
        page.get_by_role("button", name="Wrap text…").click()
        dialog.get_by_label("Apply to").select_option("cell")
        dialog.get_by_label("Text wrapping").select_option("inherit")
        dialog.get_by_role("button", name="Apply", exact=True).click()
        expect(path).to_have_css("white-space", "pre-wrap")


def test_grid_wheel_keeps_horizontal_and_vertical_gestures(page):
    page.set_viewport_size({"width": 850, "height": 700})
    grid = page.locator("#gridbody")
    page.wait_for_function("""() => {
      const box = document.getElementById('gridbody');
      return box.scrollWidth - box.clientWidth > 150;
    }""")
    grid.hover()
    page.mouse.wheel(250, 35)
    page.wait_for_function("document.getElementById('gridbody').scrollLeft > 150")
    page.mouse.wheel(-250, 0)
    page.wait_for_function("document.getElementById('gridbody').scrollLeft === 0")
    page.mouse.wheel(0, 120)
    page.wait_for_function("document.getElementById('gridbody').scrollTop > 60")
    assert grid.evaluate("box => box.scrollLeft") == 0
    page.keyboard.down("Shift")
    page.mouse.wheel(0, 180)
    page.keyboard.up("Shift")
    page.wait_for_function("document.getElementById('gridbody').scrollLeft > 100")


def test_full_cell_remains_available_in_collapsed_detail_strip(page):
    path = cell(page, 3, 4)
    path.click()
    value = path.inner_text()
    assert value
    expect(page.locator("#selected-cell-content")).to_have_text(value)
    page.click("#details-toggle")
    expect(page.locator("#details")).not_to_be_visible()
    expect(page.locator("#selected-cell-content")).to_be_visible()
    expect(page.locator("#selected-cell-content")).to_have_text(value)
    assert page.locator("#selected-cell").bounding_box()["width"] > 300
    page.click("#details-toggle")
    expect(page.locator("#details")).to_be_visible()
    expect(page.locator("#selected-cell-content")).to_have_text(value)


def test_note_column_pin_is_independent_and_persisted(page):
    header = page.locator("#head th.grid-note-column").first
    expect(header).to_have_css("left", "30px")
    header.get_by_role("button", name="Unpin note column").click()
    expect(header).to_have_css("left", "auto")
    case = page.locator("#casecombo-label").inner_text()
    page.reload()
    page.get_by_role("cell", name=case, exact=True).dblclick()
    expect(page.locator("#body tr[data-row]").first).to_be_visible()
    expect(header.get_by_role("button", name="Pin note column")).to_be_visible()
    expect(header).to_have_css("left", "auto")
    header.get_by_role("button", name="Pin note column").click()
    expect(header).to_have_css("left", "30px")


def test_artifact_tree_header_can_drag_to_each_dock_edge(page):
    handle = page.locator("#artifacts .head span")
    for side in ("left", "top", "bottom", "right"):
        work = page.locator(".work").bounding_box()
        origin = handle.bounding_box()
        x, y = work["x"] + work["width"] / 2, work["y"] + work["height"] / 2
        if side == "left":
            x = work["x"] + 8
        elif side == "right":
            x = work["x"] + work["width"] - 8
        elif side == "top":
            y = work["y"] + 8
        else:
            y = work["y"] + work["height"] - 8
        page.mouse.move(origin["x"] + 10, origin["y"] + origin["height"] / 2)
        page.mouse.down()
        page.mouse.move(x, y, steps=15)
        page.mouse.up()
        tree = page.locator("#artifacts").bounding_box()
        assert (
            abs(
                (tree["x"] if side == "left" else tree["x"] + tree["width"])
                - (work["x"] if side == "left" else work["x"] + work["width"])
            )
            < 10
            if side in ("left", "right")
            else abs(
                (tree["y"] if side == "top" else tree["y"] + tree["height"])
                - (work["y"] if side == "top" else work["y"] + work["height"])
            )
            < 10
        )


def test_one_selected_cell_copies_the_complete_original_text(server):
    import csv
    import io

    from _browser import browser_page
    from conftest import make_case

    value = 'a long evidence string with "quotes"\n' * 40
    source = io.StringIO()
    writer = csv.writer(source)
    writer.writerow(["Message", "Host"])
    writer.writerow([value, "PC01"])
    content = source.getvalue()
    case = make_case(server, "Long selected value", content)
    original = server[2] / case / "events.csv"
    assert original.read_bytes() == content.encode("utf-8")
    with browser_page(server[0], "Long selected value") as page:
        page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        expected_clipboard = _native_clipboard(page, value)
        cell(page, 0, 0).click()
        assert page.locator("#selected-cell-content").text_content() == value
        page.click("#details-toggle")
        assert page.locator("#selected-cell-content").text_content() == value
        page.keyboard.press("Control+c")
        page.wait_for_function(
            "document.querySelector('#status').textContent.includes('1 cell(s) copied')"
        )
        assert page.evaluate("navigator.clipboard.readText()") == expected_clipboard
        assert page.locator("#selected-cell-content").text_content() == value
    assert original.read_bytes() == content.encode("utf-8")
