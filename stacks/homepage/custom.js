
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
