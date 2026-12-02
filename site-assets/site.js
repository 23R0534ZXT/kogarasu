(() => {
  const views = {
    timeline: ["Timeline of case evidence", "Timeline histogram and timestamped source rows from a Kogarasu case"],
    lineage: ["Recorded process ancestry", "Process lineage view with parent, selected process, children and supporting evidence"],
    analyses: ["Analysis grid and bookmarks", "Kogarasu Analyses grid with highlighted rows and bookmarked evidence"]
  };
  const links = document.querySelectorAll("[data-view]");
  const screenshot = document.getElementById("screenshot");
  for (const button of links) button.addEventListener("click", () => {
    const view = button.dataset.view;
    const [caption, alt] = views[view];
    for (const item of links) item.setAttribute("aria-pressed", String(item === button));
    const path = `site-assets/${view}.png`;
    screenshot.src = path;
    screenshot.alt = alt;
    document.getElementById("screenshot-link").href = path;
    document.getElementById("screenshot-caption").textContent = caption;
  });
  const directory = window.featureDirectory.mount(document.getElementById("directory-controls"), "features.json");
  document.querySelectorAll('a[href="#features"]').forEach(link => link.addEventListener("click", () => directory.focus()));
})();
