document.addEventListener("DOMContentLoaded", function () {
  const toggle = document.getElementById("navToggle");
  const links = document.getElementById("navLinks");
  if (toggle && links) {
    toggle.addEventListener("click", function () {
      const expanded = toggle.getAttribute("aria-expanded") === "true";
      toggle.setAttribute("aria-expanded", String(!expanded));
      links.classList.toggle("open", !expanded);
    });
  }
  document.querySelectorAll(".flash-close").forEach(function (button) {
    button.addEventListener("click", function () {
      const flash = button.closest(".flash");
      if (flash) flash.remove();
    });
  });
});
