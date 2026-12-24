// One step at a time. Without this script the page shows every step, one below the other.
(() => {
  "use strict";
  const KEY = "ally_companion_walkthrough_2";
  const DEVICE = { windows: "On your Windows PC", mac: "On your Mac", handheld: "On your handheld" };
  const $ = (id) => document.getElementById(id);
  const all = [...document.querySelectorAll("#guide section.step")];
  let path = "";
  let index = 0;

  const isFor = (el, list) => el.dataset[list].split(" ").includes(path);

  function show(moveFocus) {
    const steps = path ? all.filter((el) => isFor(el, "paths")) : [];
    index = Math.min(Math.max(index, 0), Math.max(steps.length - 1, 0));
    const now = steps[index];
    all.forEach((el) => { el.hidden = el !== now; });
    $("choose").hidden = Boolean(now);
    $("progress").hidden = $("steps-nav").hidden = !now;
    if (now) {
      now.querySelectorAll("[data-device]").forEach((el) => { el.textContent = DEVICE[path]; });
      now.querySelectorAll("[data-only]").forEach((el) => { el.hidden = !isFor(el, "only"); });
      $("count").textContent = `Step ${index + 1} of ${steps.length}`;
      $("bar").max = steps.length;
      $("bar").value = index + 1;
      $("next").hidden = index === steps.length - 1;
    }
    try {
      if (path) localStorage.setItem(KEY, JSON.stringify({ path, index }));
      else localStorage.removeItem(KEY);
    } catch (_) {
      // Without storage the guide works too. It starts from the beginning next time.
    }
    if (moveFocus) {
      window.scrollTo(0, 0);
      (now || $("choose")).querySelector("h2").focus({ preventScroll: true });
    }
  }

  function go(newPath, newIndex) {
    path = newPath;
    index = newIndex;
    show(true);
  }

  document.querySelectorAll("#guide [data-path]").forEach((b) => b.addEventListener("click", () => go(b.dataset.path, 0)));
  $("next").addEventListener("click", () => go(path, index + 1));
  $("back").addEventListener("click", () => (index ? go(path, index - 1) : go("", 0)));
  $("change").addEventListener("click", () => go("", 0));

  // The start page links here with the device already chosen. Otherwise go on where this browser stopped.
  const wanted = new URLSearchParams(location.search).get("on");
  try {
    const place = JSON.parse(localStorage.getItem(KEY) || "null");
    if (place && Object.hasOwn(DEVICE, place.path) && Number.isInteger(place.index)) ({ path, index } = place);
  } catch (_) {
    // A damaged entry only means starting from the beginning.
  }
  if (wanted && Object.hasOwn(DEVICE, wanted) && wanted !== path) {
    path = wanted;
    index = 0;
  }
  show(false);
})();
