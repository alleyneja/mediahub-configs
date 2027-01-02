
// Phone top bar (2027-01-02): Homepage sets theme-color from `color: slate`
// (#1e293b), which iOS uses for the status bar. Force the aurora's dark base.
// Observed because Homepage can re-render <head> after load.
(() => {
  const dark = "#08090c";
  const apply = () =>
    document.querySelectorAll('meta[name="theme-color"]').forEach((m) => {
      if (m.content !== dark) m.content = dark;
    });
  apply();
  new MutationObserver(apply).observe(document.head, { childList: true, subtree: true, attributes: true });
})();

// Label the three search bars (order must match widgets.yaml).
(() => {
  const labels = ["Search Google", "Search movies & TV", "Search music"];
  const apply = () =>
    document.querySelectorAll(".information-widget-search input").forEach((el, i) => {
      if (labels[i] && el.placeholder !== labels[i]) el.placeholder = labels[i];
    });
  apply();
  new MutationObserver(apply).observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["placeholder"] });
})();

// Home-screen iPhone apps can keep an old custom.css (seen 2027-01-02: new
// custom.js, stylesheet never re-requested). Load a fresh copy, then drop the
// old one so its rules cannot linger.
(() => {
  const old = document.querySelector('link[rel="stylesheet"][href="/api/config/custom.css"]');
  if (!old) return;
  const fresh = old.cloneNode();
  fresh.href = "/api/config/custom.css?t=" + Date.now();
  fresh.onload = () => old.remove();
  old.after(fresh);
})();
