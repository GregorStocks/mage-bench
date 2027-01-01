// @vitest-environment happy-dom
import { readFileSync } from "node:fs";
import { expect, test } from "vitest";
import { initGoldenViewerPage } from "../../src/scripts/init-golden-viewer.js";
import { parseJSON5 } from "../../src/utils/parse-json5.ts";

test("the golden page shows raw results and lets you isolate each player's delivered chat", () => {
  const slug = "chat_between_players";
  const template = document.createElement("template");
  template.innerHTML = readFileSync(`dist/golden/${slug}/index.html`, "utf8");
  const root = template.content.querySelector("#visualizer");
  const game = parseJSON5(readFileSync(`../tests/golden/exports/${slug}.json5`, "utf8"));
  history.replaceState(null, "", `/golden/${slug}/`);
  initGoldenViewerPage({ root });

  const list = root.querySelector("#action-list");
  const results = [...list.querySelectorAll(".llm-tool-detail pre")].map(el => JSON.parse(el.textContent));
  const expected = game.llm_events.filter(event => event.type === "tool_call").map(event => event.result);
  expect(results).toHaveLength(expected.length);
  expect(results).toEqual(expect.arrayContaining(expected));

  const select = (id, value) => {
    const filter = root.querySelector("#" + id);
    filter.value = value;
    filter.dispatchEvent(new Event("change"));
  };
  select("event-type-filter", "chat");
  expect([...list.children].map(el => el.textContent)).toEqual([
    "chatTestPlayer: Good luck have fun!", "chatOpponent: You too, glhf!",
  ]);
  select("player-filter", "Opponent");
  expect(list.textContent).toBe("chatOpponent: You too, glhf!");
  root.querySelector("#btn-start").click();
  expect(list.childElementCount).toBe(0);
  root.querySelector("#btn-end").click();
  expect(list.textContent).toBe("chatOpponent: You too, glhf!");
});
