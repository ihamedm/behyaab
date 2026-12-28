(function () {
  var key = "behyaab-theme";
  var root = document.documentElement;
  var saved = null;
  try {
    saved = localStorage.getItem(key);
  } catch (e) {}
  var theme =
    saved ||
    (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches
      ? "dark"
      : "light");
  if (theme === "dark") {
    root.setAttribute("data-theme", "dark");
  } else if (saved) {
    root.setAttribute("data-theme", "light");
  }
  function toggle() {
    var next = root.getAttribute("data-theme") === "dark" ? "light" : "dark";
    root.setAttribute("data-theme", next);
    try {
      localStorage.setItem(key, next);
    } catch (e) {}
  }
  document.addEventListener("DOMContentLoaded", function () {
    var buttons = document.querySelectorAll("[data-toggle-theme]");
    for (var i = 0; i < buttons.length; i++) {
      buttons[i].addEventListener("click", toggle);
    }
  });
})();
