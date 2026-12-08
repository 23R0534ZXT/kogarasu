"""Shared, side-effect-free control identity and event tracking script."""

# Name controls by command value and physical context, not just an attribute
# name or common class. The structural path distinguishes repeated controls.
TRACK = r"""
(() => {
  if (window.__fbTouched) return;
  // A reload must not forget what was already touched in this tab.
  const storageKey = "__fbTouchedV2";
  let stored = [];
  try { stored = JSON.parse(sessionStorage.getItem(storageKey) || "[]"); } catch (_) { /* no storage */ }
  const touched = (window.__fbTouched = new Set(stored));
  const interactive = (n) => n.matches &&
    n.matches("button, a, input, select, textarea, summary, [role=button], [data-act], [data-menu], [data-tab], [data-sub]");
  const key = (el) => {
    for (let n = el; n && n.nodeType === 1; n = n.parentElement) {
      if (!interactive(n)) continue;
      const tag = n.tagName.toLowerCase();
      if (n.id) return tag + "#" + n.id;
      const attrs = n.getAttributeNames().filter(a => a.startsWith("data-")).sort()
        .map(a => "[" + a + "=" + JSON.stringify(n.getAttribute(a)) + "]").join("");
      const scope = n.parentElement && n.parentElement.closest("[id]");
      const parts = [];
      for (let node = n; node && node !== scope; node = node.parentElement) {
        const index = node.parentElement ? [...node.parentElement.children].indexOf(node) : 0;
        parts.unshift(node.tagName.toLowerCase() + ":" + index);
      }
      const name = tag + (attrs || "." + (n.className || "").toString().split(" ")[0]);
      return (scope ? "#" + scope.id : "document") + "/" + name + "@" + parts.join("/");
    }
    return null;
  };
  window.__fbKey = key;
  for (const type of ["click", "dblclick", "change", "input", "keydown", "contextmenu", "mousedown"]) {
    document.addEventListener(type, (event) => {
      const k = key(event.target);
      if (k && !touched.has(k)) {
        touched.add(k);
        try { sessionStorage.setItem(storageKey, JSON.stringify([...touched])); } catch (_) { /* no storage */ }
      }
    }, true);
  }
})();
"""
