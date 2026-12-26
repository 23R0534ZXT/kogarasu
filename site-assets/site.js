(() => {
  const links = document.querySelectorAll("[data-view]");
  const screenshot = document.getElementById("screenshot");
  const caption = document.getElementById("screenshot-caption");
  const views = {
    timeline: ["timeline.webp", caption.textContent, screenshot.alt],
    analyses: ["analyses.webp", "20 matching logons in demo.csv", "Analyses grid filtered to Interactive logon with the first record selected"],
    lineage: ["lineage.webp", "Recorded launch of PowerShell on WK-01", "Process lineage with the parent, selected process, child and two source records"],
    "my-graphs": ["my-graphs-network.webp", "Network topology in My graphs", "Diagram of a perimeter firewall and a core switch connecting a workstation, application server and data store"],
    "report-studio": ["report-studio.webp", "Client report for a workstation access review", "Report editor with a section outline, investigation summary, case snapshot and document checks"]
  };
  for (const button of links) button.addEventListener("click", () => {
    const [file, description, alt] = views[button.dataset.view];
    for (const item of links) item.setAttribute("aria-pressed", String(item === button));
    const path = `site-assets/${file}`;
    screenshot.src = path;
    screenshot.alt = alt;
    document.getElementById("screenshot-link").href = path;
    document.getElementById("full-size").href = path;
    caption.textContent = description;
  });
  document.querySelector(".screenshot-tabs").hidden = false;

  if (!window.featureDirectory) return;
  const controls = document.getElementById("directory-controls");
  window.featureDirectory.mount(controls, "features.json");
  const search = controls.querySelector('input[type="search"]');
  // Firefox can clear the first focus when fragment navigation completes.
  // Leave the user alone if they already moved to another control.
  window.addEventListener("hashchange", () => {
    if (location.hash === "#features" && document.activeElement === document.body) {
      search.focus({preventScroll: true});
    }
  });
  document.querySelectorAll('a[href="#features"]').forEach(link => link.addEventListener("click", () => {
    // Let the fragment scroll to the heading before moving keyboard focus to search.
    requestAnimationFrame(() => search.focus({preventScroll: true}));
  }));
})();
