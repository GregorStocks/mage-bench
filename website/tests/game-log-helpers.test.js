import { describe, expect, it } from "vitest";

import { chosenDisplayText, decodeHtmlEntitiesOnce, plainDecisionText, requestedChoice } from "../src/scripts/game-log-helpers.ts";

describe("decodeHtmlEntitiesOnce", () => {
  it("decodes a single layer of named entities", () => {
    expect(decodeHtmlEntitiesOnce("Good luck &lt;friend&gt; &amp; have fun"))
      .toBe("Good luck <friend> & have fun");
  });

  it("does not double-decode amp-escaped named entities", () => {
    expect(decodeHtmlEntitiesOnce("&amp;lt;")).toBe("&lt;");
  });

  it("decodes a single layer of numeric entities", () => {
    expect(decodeHtmlEntitiesOnce("&#60;")).toBe("<");
  });

  it("decodes XMage punctuation and emoji and leaves ordinary text alone", () => {
    expect(decodeHtmlEntitiesOnce("&lsquo;gg&rsquo; &mdash; &#128293; &#x1f525; &unknown;"))
      .toBe("‘gg’ — 🔥 🔥 &unknown;");
  });

  it("does not double-decode amp-escaped numeric entities", () => {
    expect(decodeHtmlEntitiesOnce("&amp;#60;")).toBe("&#60;");
  });
});

describe("plainDecisionText", () => {
  it.each([
    ["Mulligan <font color=#ffff00>down to 6 cards</font>?", "Mulligan down to 6 cards?"],
    ["Choose mode<br><font object_id='a'>Abzan Charm</font> [abc]", "Choose mode Abzan Charm [abc]"],
    ["Pay {G}<div style='font-size:11pt'><font color='#90EE90'>Harmonize</font> [d73]</div>", "Pay {G} Harmonize [d73]"],
    ["<i>Imprint</i> &mdash; Exile a creature", "Imprint — Exile a creature"],
    ["Choose a card with power < 3 and toughness > 1", "Choose a card with power < 3 and toughness > 1"],
    ["&lt;font&gt; &amp;lt; <other>text</other>", "<font> &lt; <other>text</other>"],
  ])("renders %s as plain decision text", (input, expected) => {
    expect(plainDecisionText(input)).toBe(expected);
  });

  it("also cleans a truncated ability description without changing the recorded choice", () => {
    const description = "Equip {2} <i>({2}: Attach to ... [Activate]";
    const choices = [{ description }];
    expect(chosenDisplayText({ chosen: 0, choices })).toBe("Equip {2} ({2}: Attach to ... [Activate]");
    expect(choices[0].description).toBe(description);
  });
});

it("shows the attempted combat declaration without leaking later rejections", () => {
  const decision = {
    choices: [{ id: "p4", name: "Goblin" }, { id: "p5", name: "Elf" }],
    action_result: {
      error_code: "batch_failed", declared: ["p4"], failed: [{ id: "p5", reason: "tapped" }],
    },
    chosen_args: { attackers: ["p4", "p5"] },
  };
  expect(requestedChoice(decision, decision.chosen_args)).toBe("Attack with Goblin, Elf");
  expect(chosenDisplayText(decision)).toBe("Attack with Goblin · Rejected p5 (tapped)");
});
