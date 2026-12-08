"""Bounded robustness checks; the erasure result is a harmless simulated response."""

import httpx
from _audit import command
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect


def test_native_progress_cannot_be_dismissed_during_a_pending_simulated_operation(page):
    # No service-side erasure action is executed. The endpoint is fully replaced
    # for this test with a fake pending job; exercise only native-dialog handling.
    page.evaluate("""() => {
      const fixture = document.createElement('div');
      fixture.innerHTML = '<form class="erase-form" action="/case/synthetic-placeholder">'
        + '<button type="submit">Start simulated operation</button></form>'
        + '<dialog id="driver-erasure"><progress max="100"></progress><output></output>'
        + '<button type="button">Close simulation</button></dialog>';
      document.body.append(fixture);
    }""")
    completed = False
    page.route(
        "**/api/cases/synthetic-placeholder/destruction/jobs",
        lambda route: route.fulfill(json={"job": "fake-job"}),
    )

    def result(route):
        if completed:
            route.fulfill(
                json={
                    "status": "done",
                    "progress": {"percent": 100},
                    "message": "Simulation finished",
                    "result": {
                        "status": "done",
                        "deleted_files": 0,
                        "files": 0,
                        "certificate": "simulated result",
                    },
                }
            )
        else:
            route.fulfill(
                json={"status": "running", "progress": {"percent": 10}, "message": "Waiting"}
            )

    page.route("**/api/cases/synthetic-placeholder/destruction/jobs/fake-job", result)
    page.get_by_role("button", name="Start simulated operation").click()
    dialog = page.locator("#driver-erasure")
    expect(dialog.locator("output")).to_contain_text("Waiting")
    page.keyboard.press("Escape")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("button", name="Close simulation")).to_be_disabled()
    completed = True
    expect(dialog.locator("output")).to_contain_text("simulated result")
    expect(dialog.get_by_role("button", name="Close simulation")).to_be_enabled()


def test_diagram_drop_uses_the_same_logical_coordinates_at_interface_zoom(server):
    name = "Zoomed diagram coordinates"
    make_case(server, name, "Name\nOne\n")
    with browser_page(server[0], name, width=2100, height=1200) as page:
        page.evaluate("browserPreferences.setItem('fireblade.scale','1.5'); applyScale()")
        command(page, "show-graph", menu="findings")
        page.get_by_label("Graph scope").select_option(label="My graphs")
        canvas = page.get_by_role("region", name="Diagram canvas")
        expect(canvas).to_be_visible()
        page.evaluate("analystGraphs.open()")
        # A synthetic drag-and-drop gesture at a known physical point on the canvas.
        # The program positions a dropped component 40 logical px left / 20 above.
        page.evaluate("""() => {
          const stage = $('diagram-stage'), bounds = stage.getBoundingClientRect();
          const x = bounds.x + 100 * bounds.width / stage.offsetWidth;
          const y = bounds.y + 80 * bounds.height / stage.offsetHeight;
          const dataTransfer = new DataTransfer();
          dataTransfer.setData('application/x-kogarasu-diagram', 'server');
          stage.parentElement.dispatchEvent(new DragEvent('drop', {clientX:x,clientY:y,dataTransfer,bubbles:true,cancelable:true}));
        }""")
        node = canvas.get_by_role("button", name="Server", exact=True)
        expect(node).to_be_visible()
        xy = node.evaluate("node => [parseInt(node.style.left), parseInt(node.style.top)]")
        assert abs(xy[0] - 60) <= 1 and abs(xy[1] - 60) <= 1, xy


def test_workspace_splitter_can_be_resized_with_the_keyboard(page):
    bar = page.locator(".splitter.vsplit")
    tree = page.locator("#artifacts")
    before = tree.bounding_box()["width"]
    key = "ArrowLeft" if tree.bounding_box()["x"] > bar.bounding_box()["x"] else "ArrowRight"
    bar.focus()
    page.keyboard.press(key)
    after = tree.bounding_box()["width"]
    assert after > before
    expect(bar).to_be_focused()


def test_redacted_draft_delivery_requires_the_explicit_preview_acknowledgement(server):
    case = make_case(server, "Masked draft review", "Name\nLab label\n")
    path = f"{server[0]}/api/cases/{case}/report-drafts"
    draft = httpx.post(path, json={"title": "Draft with Lab label"}).raise_for_status().json()
    with browser_page(server[0], "Masked draft review") as page:
        command(page, "report-drafts", menu="case")
        page.get_by_role("button", name=draft["title"], exact=True).click()
        page.click("#draft-open-export")
        page.fill("#draft-redactions", "Lab label")
        export = page.get_by_role("button", name="Export HTML")
        export.click()
        acknowledge = page.locator("#draft-review-confirm")
        expect(acknowledge).to_be_enabled()
        expect(acknowledge).not_to_be_checked()
        export.click()
        expect(page.locator("#draft-export-result")).to_contain_text("confirm", ignore_case=True)
        assert page.locator("#draft-export-result a").count() == 0
        acknowledge.check()
        export.click()
        link = page.locator("#draft-export-result a")
        expect(link).to_be_visible()
        content = httpx.get(server[0] + link.get_attribute("href")).raise_for_status().text
        assert "Lab label" not in content


def test_common_api_helpers_keep_structured_errors_and_connection_failure_status(page):
    # All HTTP methods are intercepted on an inert test URL. The assertions
    # exercise only the application's common error-reporting boundary.
    page.route(
        "**/api/ui-error-fixture/validation",
        lambda route: route.fulfill(
            status=422,
            json={"detail": [{"loc": ["body", "label"], "msg": "Field required"}]},
        ),
    )
    page.route(
        "**/api/ui-error-fixture/offline",
        lambda route: route.abort("failed"),
    )
    page.route(
        "**/api/ui-error-fixture/malformed",
        lambda route: route.fulfill(status=200, content_type="text/plain", body="Not JSON"),
    )
    results = page.evaluate("""async () => {
      const read = [
        path => api(path), path => apiAbortable(path, new AbortController().signal),
        path => apiPost(path, {}), path => apiPatch(path, {}),
        path => apiPut(path, {}), path => apiDelete(path)
      ];
      const result = {};
      for (const kind of ["validation", "offline", "malformed"]) {
        result[kind] = await Promise.all(read.map(async load => {
          try { await load("/api/ui-error-fixture/" + kind); return {ok:true}; }
          catch(error) { return {status:error.status, message:error.message}; }
        }));
      }
      return result;
    }""")
    assert all(
        result["status"] == 422 and "body.label: Field required" in result["message"]
        for result in results["validation"]
    )
    assert all(
        result.get("status") == 0 and "connect" in result["message"].lower()
        for result in results["offline"]
    )
    assert all(
        result.get("status") == 200 and "unreadable" in result["message"].lower()
        for result in results["malformed"]
    )
    assert not page.evaluate("downloadFrom('/api/ui-error-fixture/validation')")
    expect(page.locator("#status")).to_contain_text("body.label: Field required")
