"use strict";

const CHECK_EVERY = 1000;
const working = document.getElementById("working");
const form = document.querySelector("form.ask");

function waitForTheAnswer() {
  const time = document.getElementById("time");
  const started = Date.now();
  const timer = setInterval(async () => {
    const seconds = Math.round((Date.now() - started) / 1000);
    time.textContent = `${seconds} s`;
    try {
      const page = await fetch(location.href, { cache: "no-store" });
      if (page.status !== 202) {
        clearInterval(timer);
        location.reload();
      }
    } catch {
      time.textContent = "The program does not answer. Look in the terminal where it runs.";
    }
  }, CHECK_EVERY);
}

function light(marks) {
  for (const element of document.querySelectorAll("[data-marks]")) {
    const own = element.dataset.marks.split(" ");
    element.classList.toggle("lit", own.some((mark) => marks.includes(mark)));
  }
}

function marksAt(event) {
  const element = event.target.closest?.("[data-marks]");
  return element ? element.dataset.marks.split(" ") : [];
}

if (working) {
  waitForTheAnswer();
}
if (form) {
  const button = form.querySelector("button");
  form.addEventListener("submit", () => {
    button.disabled = true;
  });
  addEventListener("pageshow", () => {
    button.disabled = false;
  });
}
document.addEventListener("pointerover", (event) => light(marksAt(event)));
document.addEventListener("focusin", (event) => light(marksAt(event)));
