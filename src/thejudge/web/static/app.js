// The Judge: the little JS the CSP allows (same-origin file, no inline handlers).
document.addEventListener("DOMContentLoaded", () => {
  const all = document.getElementById("select-all");
  if (all) {
    all.addEventListener("change", () => {
      document.querySelectorAll("input.pick").forEach((box) => { box.checked = all.checked; });
    });
  }
});

// Clear the "add links" box after a successful submit.
document.addEventListener("htmx:afterRequest", (event) => {
  const form = event.detail.elt;
  if (form && form.id === "add-form" && event.detail.successful) form.reset();
});
