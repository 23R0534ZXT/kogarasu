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
    page.route("**/analyses/0/rules", lambda route: pending.append(route), times=1)
    page.locator("#search").fill("bob")
    with page.expect_request("**/analyses/0/rules"):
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
