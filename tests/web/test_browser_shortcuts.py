"""Keyboard preferences and independent navigation feedback in the Host."""

from _audit import command


def test_assign_a_shortcut_in_help_and_use_it_after_reload(page):
    command(page, "shortcuts", menu="help")
    page.get_by_label("Command to bind").select_option("messages")
    capture = page.get_by_label("Key combination")
    capture.focus()
    capture.press("Alt+Shift+j")
    page.get_by_role("button", name="Save shortcut", exact=True).click()
    assert "Alt+Shift+J" in page.locator("#shortcut-feedback").inner_text()
    page.keyboard.press("Escape")
    page.reload()
    page.wait_for_selector("#menubar")
    page.locator("body").click(position={"x": 3, "y": 2})
    page.keyboard.press("Alt+Shift+j")
    page.wait_for_selector("#messages-modal.show")
    page.keyboard.press("Escape")
    command(page, "shortcuts", menu="help")
    page.get_by_label("Command to bind").select_option("global-search")
    capture.focus()
    capture.press("Alt+Shift+j")
    page.get_by_role("button", name="Save shortcut", exact=True).click()
    assert "already" in page.locator("#shortcut-feedback").inner_text().lower()
    page.get_by_label("Command to bind").select_option("messages")
    page.get_by_role("button", name="Clear shortcut", exact=True).click()
    page.keyboard.press("Escape")
    page.keyboard.press("Alt+Shift+j")
    assert page.locator("#messages-modal").is_hidden()
    command(page, "palette", menu="help")
    assert page.get_by_role("combobox", name="Find a command").is_visible()


def test_rows_appear_while_colour_rule_metadata_is_pending(page):
    page.wait_for_function("rowsRequest === null")
    pending = []
    page.route("**/analyses/0/rules?resolve=false", lambda route: pending.append(route), times=1)
    page.locator("#search").fill("bob")
    with page.expect_request("**/analyses/0/rules?resolve=false"):
        page.locator("#search").press("Enter")
    try:
        page.wait_for_function(
            "document.querySelectorAll('#body tr[data-row]').length === 20", timeout=2500
        )
        page.get_by_role("tab", name="Cases", exact=True).click()
        assert page.locator("#cases-view").is_visible()
    finally:
        if pending:
            pending[0].continue_()


def test_alt_bookmark_shortcut_marks_only_the_selected_timeline_row(page):
    from playwright.sync_api import expect

    command(page, "shortcuts", menu="help")
    page.get_by_label("Command to bind").select_option("mark-selection")
    page.get_by_label("Key combination").press("Alt+b")
    page.get_by_role("button", name="Save shortcut").click()
    page.keyboard.press("Escape")
    analysis_row = page.locator("#body tr[data-row='1']")
    analysis_row.locator("td[data-cell='0']").click()
    page.click("#tab-timeline")
    page.click("#timeline-build")
    event = page.locator("#timeline-rows tr[data-tl-row='2']")
    event.click()
    page.keyboard.press("Alt+b")
    expect(event).to_contain_text("★")
    page.click("#tab-analyses")
    expect(analysis_row.locator(".markcell .marked")).to_have_count(0)


def test_command_shortcut_after_closing_the_focused_search(page):
    page.keyboard.press("Control+f")
    search = page.locator("#global-text")
    search.wait_for()
    search.focus()
    # A compositor frame may not yet have moved keyboard targeting away from the closed input.
    page.evaluate("""() => {
      const field = document.activeElement;
      const send = options => field.dispatchEvent(new KeyboardEvent('keydown', {
        bubbles: true, cancelable: true, ...options
      }));
      send({key: 'Escape'});
      send({key: 'k', ctrlKey: true});
    }""")
    page.locator("#palette-modal.show").wait_for(timeout=3000)


def test_shortcuts_unpin_each_side_and_list_recent_grid_commands(page):
    from playwright.sync_api import expect

    commands = page.get_by_label("Command to bind")
    keys = page.get_by_label("Key combination")
    command(page, "shortcuts", menu="help")
    for action in (
        "filter-history",
        "grid-timeline",
        "grid-wrap",
        "select-entire-row",
        "view:memory",
    ):
        assert commands.locator(f'option[value="{action}"]').count() == 1
    page.get_by_text("Built-in shortcuts", exact=True).click()
    expect(page.get_by_text("toggle its entire row", exact=False)).to_be_visible()
    for action, chord in (
        ("unpin-active-left", "Alt+Shift+g"),
        ("unpin-active-right", "Alt+Shift+h"),
    ):
        commands.select_option(action)
        keys.press(chord)
        page.get_by_role("button", name="Save shortcut", exact=True).click()
        expect(page.locator("#shortcut-feedback")).to_contain_text(" uses ")
    page.keyboard.press("Escape")

    row = page.locator("#body tr[data-row]").first
    left = row.locator('[data-cell="1"]')
    right = row.locator('[data-cell="3"]')
    left.click(button="right")
    page.locator('#row-menu [data-act="pin-column"]').click()
    right.click(button="right")
    page.locator('#row-menu [data-act="pin-column-right"]').click()
    left.click()
    page.keyboard.press("Alt+Shift+g")
    expect(page.locator("#head th[data-column].pinned-left")).to_have_count(0)
    expect(page.locator("#head th[data-column].pinned-right")).to_have_count(1)
    page.keyboard.press("Alt+Shift+h")
    chooser = page.locator("#pin-field-modal")
    expect(chooser).to_be_visible()
    expect(chooser.locator("select option")).to_have_count(1)
    chooser.get_by_role("button", name="Unpin", exact=True).click()
    expect(page.locator("#head th[data-column].pinned-right")).to_have_count(0)
