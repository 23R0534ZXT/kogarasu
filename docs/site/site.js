(() => {
  const views = {
    timeline: ["timeline.webp", "Timeline of case evidence", "Timeline histogram and timestamped source rows from a Kogarasu case"],
    lineage: ["lineage.webp", "Recorded process ancestry", "Process lineage view with parent, selected process, children and supporting evidence"],
    analyses: ["analyses.webp", "Analysis grid and bookmarks", "Kogarasu Analyses grid with highlighted rows and bookmarked evidence"],
    "my-graphs": ["my-graphs-network.webp", "Segmented network and custom appliance in My graphs", "My graphs canvas with a gateway, custom Team appliance and a core switch joining devices in two network zones"],
    "report-studio": ["report-studio.webp", "Editing a client report in Kogarasu", "Kogarasu report editor with two confirmed observations, their source rows, a section outline and the saved revision"]
  };
  const links = document.querySelectorAll("[data-view]");
  const screenshot = document.getElementById("screenshot");
  for (const button of links) button.addEventListener("click", () => {
    const view = button.dataset.view;
    const [file, caption, alt] = views[view];
    for (const item of links) item.setAttribute("aria-pressed", String(item === button));
    const path = `site-assets/${file}`;
    screenshot.src = path;
    screenshot.alt = alt;
    document.getElementById("screenshot-link").href = path;
    document.getElementById("screenshot-caption").textContent = caption;
  });
  const directory = window.featureDirectory.mount(document.getElementById("directory-controls"), "features.json");
  document.querySelectorAll('a[href="#features"]').forEach(link => link.addEventListener("click", () => directory.focus()));
})();
