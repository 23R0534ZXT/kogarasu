"""Desktop Preferences remains readable after runtime and profile details both load."""

from _audit import command, select


def test_preferences_keeps_runtime_and_profiles_readable(page):
    page.set_viewport_size({"width": 1440, "height": 857})
    page.get_by_role("button", name="View", exact=True).click()
    page.get_by_role("button", name="Preferences…", exact=True).click()
    dialog = page.get_by_role("dialog", name="Preferences", exact=True)
    dialog.locator("#prefs-runtime label").nth(2).wait_for()
    dialog.locator("#prefs-profiles label").nth(2).wait_for()

    for section in ("prefs-runtime", "prefs-profiles"):
        panel = dialog.locator(f"#{section}")
        height, three_rows = panel.evaluate(
            """panel => [
                panel.clientHeight,
                panel.querySelectorAll("label")[2].getBoundingClientRect().bottom
                    - panel.querySelector("label").getBoundingClientRect().top,
            ]"""
        )
        assert height >= three_rows, (
            f"{section} fits {height}px, needs {three_rows}px for three rows"
        )
        panel.locator("label").first.hover()
        page.mouse.wheel(0, 72)
        page.wait_for_function("id => document.getElementById(id).scrollTop > 0", arg=section)


def test_workspace_exposes_colour_editing_only_for_custom_palette(page):
    page.get_by_role("button", name="Workspace…", exact=True).first.click()
    dialog = page.get_by_role("dialog", name="Display settings", exact=True)
    palette = dialog.get_by_label("Palette", exact=True)
    colours = dialog.locator("#palette-colours")

    assert palette.input_value() == "light"
    assert not colours.is_visible(), "Light preset should hide the colour controls"
    palette.select_option("dark")
    assert not colours.is_visible(), "Dark preset should hide the colour controls"
    palette.select_option("custom")
    assert colours.is_visible()
    dialog.get_by_role("button", name="Reset to the preset").click()
    assert palette.input_value() == "light"
    assert not colours.is_visible()


def test_custom_palette_keeps_dark_surfaces_after_reload(page):
    workspace = page.get_by_role("button", name="Workspace…", exact=True).first
    dialog = page.get_by_role("dialog", name="Display settings", exact=True)
    palette = dialog.get_by_label("Palette", exact=True)

    def surfaces():
        return page.locator("#tab-hayabusa, #settings-modal h3, #palette-theme").evaluate_all(
            """elements => elements.map(element => {
                const style = getComputedStyle(element);
                return [style.color, style.backgroundColor];
            })"""
        )

    workspace.click()
    palette.select_option("dark")
    dark_surfaces = surfaces()
    palette.select_option("custom")
    assert surfaces() == dark_surfaces

    page.reload()
    workspace.click()
    assert palette.input_value() == "custom"
    assert surfaces() == dark_surfaces


def test_copy_headers_checkbox_reflects_saved_clipboard_preference(page):
    case_name = page.locator("#casecombo-label").inner_text()
    command(page, "preferences")
    dialog = page.get_by_role("dialog", name="Preferences", exact=True)
    include_headers = dialog.get_by_role("checkbox", name="Include the headers when copying rows")
    include_headers.uncheck()
    dialog.get_by_role("button", name="Close", exact=True).click()

    page.reload()
    page.get_by_role("tab", name="Cases", exact=True).click()
    page.get_by_role("cell", name=case_name, exact=True).dblclick()
    select(page, 0)
    command(page, "copy-row")
    page.get_by_text("1 row(s) copied as a table", exact=True).wait_for()
    copied_rows = page.evaluate("navigator.clipboard.readText()").splitlines()
    assert len(copied_rows) == 1 and "alice" in copied_rows[0]

    command(page, "preferences")
    assert not include_headers.is_checked(), (
        "Checkbox should display the saved unchecked preference"
    )
