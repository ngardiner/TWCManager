// live.js against a real DOM: jsdom loads the scripts as a page does.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { JSDOM } = require("jsdom");

const JS = path.join(__dirname, "../../lib/TWCManager/Control/static/js");

function page(t, body) {
  const dom = new JSDOM(`<!DOCTYPE html><body>${body}</body>`, {
    runScripts: "outside-only",
  });
  t.after(() => dom.window.close());
  for (const file of ["format.js", "live.js"]) {
    dom.window.eval(fs.readFileSync(path.join(JS, file), "utf8"));
  }
  return dom.window;
}

test("a keyed list follows the order of each poll and keeps surviving entries", (t) => {
  const { Live, document } = page(t, `
    <div id="cars" data-keyed-list="cars" data-template="car"></div>
    <template id="car"><p data-field=".name"></p></template>`);
  const cars = document.getElementById("cars");
  const poll = (...names) => {
    Live.bind(document.body, { cars: names.map((n) => ({ key: n, name: "car " + n })) });
    return [...cars.children];
  };
  const shown = () => [...cars.children].map((el) => el.textContent);

  const [a, , c] = poll("A", "B", "C");
  assert.deepEqual(shown(), ["car A", "car B", "car C"]);

  const second = poll("C", "A");
  assert.deepEqual(shown(), ["car C", "car A"]);
  assert.ok(second[0] === c && second[1] === a, "entries were rebuilt");

  const third = poll("C", "A", "D");
  assert.deepEqual(shown(), ["car C", "car A", "car D"]);
  assert.ok(third[0] === c && third[1] === a, "entries were rebuilt");
});

test("a nested entry shows its own values, not those of the entry or page around it", (t) => {
  const { Live, document } = page(t, `
    <h1 data-field="name"></h1>
    <div data-keyed-list="points" data-template="point"></div>
    <template id="point"><section>
      <h2 data-field=".name"></h2>
      <div data-keyed-list=".cars" data-template="car"></div>
    </section></template>
    <template id="car"><p data-field=".name"></p></template>`);
  Live.bind(document.body, {
    name: "home",
    points: [
      { key: "P1", name: "garage", cars: [{ key: "V1", name: "red" }, { key: "V2", name: "blue" }] },
      { key: "P2", name: "drive", cars: [{ key: "V3", name: "grey" }] },
    ],
  });
  const shown = [...document.querySelectorAll("h1, h2, p")].map((el) => el.textContent);
  assert.deepEqual(shown, ["home", "garage", "red", "blue", "drive", "grey"]);
});

test("markup in a value is shown as text", (t) => {
  const { Live, Format, document } = page(t, `
    <p data-field="name"></p>
    <table><tbody data-list="cars" data-row="nameCell"></tbody></table>`);
  Format.nameCell = (car) => [car.name];
  const name = "<img src=x>";
  Live.bind(document.body, { name, cars: [{ name }] });
  assert.equal(document.querySelector("p").textContent, name);
  assert.equal(document.querySelector("td").textContent, name);
  assert.equal(document.querySelector("img"), null);
});

const INTERVAL = 1000;
const answer = (watts) => async () => ({ ok: true, status: 200, json: async () => ({ watts }) });
const failures = {
  "a refused connection": { fetch: async () => { throw new TypeError("Failed to fetch"); }, after: 0 },
  "an HTTP 500": { fetch: async () => ({ ok: false, status: 500, json: async () => ({}) }), after: 0 },
  // live.js gives up on it after two intervals
  "a request that hangs": {
    fetch: (url, { signal }) => new Promise((resolve, reject) => {
      signal.addEventListener("abort", () => reject(new Error("aborted")));
    }),
    after: 2 * INTERVAL,
  },
};

for (const [name, failure] of Object.entries(failures)) {
  test(`${name} shows the offline notice until the next good poll`, async (t) => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const window = page(t, `<p data-field="watts"></p>`);
    window.setTimeout = setTimeout;
    window.clearTimeout = clearTimeout;
    const settle = () => new Promise((resolve) => setImmediate(resolve));
    const elapse = async (ms) => { t.mock.timers.tick(ms); await settle(); };
    const watts = () => window.document.querySelector("p").textContent;
    const offline = () => {
      const notice = window.document.querySelector(".live-offline");
      return notice !== null && !notice.hidden;
    };

    window.fetch = answer(100);
    window.Live.start({ urls: ["/api/getStatus"], interval: INTERVAL });
    await settle();
    assert.deepEqual([watts(), offline()], ["100", false]);

    window.fetch = failure.fetch;
    await elapse(INTERVAL);
    await elapse(failure.after);
    assert.deepEqual([watts(), offline()], ["100", true]);

    window.fetch = answer(200);
    await elapse(INTERVAL);
    assert.deepEqual([watts(), offline()], ["200", false]);
  });
}
