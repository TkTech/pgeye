(function () {
  var system = matchMedia("(prefers-color-scheme: dark)");
  var choice;
  try { choice = localStorage.getItem("pgeye.theme"); } catch (e) {}

  function apply() {
    var theme = choice === "light" || choice === "dark"
      ? choice : system.matches ? "dark" : "light";
    document.documentElement.setAttribute("data-bs-theme", theme);
    document.querySelectorAll("source[data-dark-screenshot]").forEach(function (source) {
      source.media = theme === "dark" ? "all" : "not all";
    });
  }

  apply();
  system.addEventListener("change", apply);
  document.addEventListener("DOMContentLoaded", function () {
    apply();
    var btn = document.querySelector(".theme-toggle");
    if (!btn) return;
    btn.hidden = false;
    btn.addEventListener("click", function () {
      choice = document.documentElement.dataset.bsTheme === "dark" ? "light" : "dark";
      try { localStorage.setItem("pgeye.theme", choice); } catch (e) {}
      apply();
    });
  });
})();
