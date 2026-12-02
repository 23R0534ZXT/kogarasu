def test_browser_formats_derived_instants_without_rounding_or_guessing_a_date(page):
    assert page.evaluate("typeof caseTime") == "function"
    assert (
        page.evaluate("caseTime('2026-03-29T00:15:00.001234567Z', 'Europe/Paris')")
        == "2026-03-29 01:15:00.001234567+01:00"
    )
    assert (
        page.evaluate("caseTime('2026-03-29T01:15:00.001234567Z', 'Europe/Paris')")
        == "2026-03-29 03:15:00.001234567+02:00"
    )
    assert page.evaluate("caseTime('2026-10-25T02:30:00+02:00', 'UTC')") == "2026-10-25 00:30:00Z"
    assert page.evaluate("caseTime('2026-03-29', 'America/New_York')") == "2026-03-29"
