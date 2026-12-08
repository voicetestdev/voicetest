import { describe, it, expect, beforeEach } from "vitest";
import { followScroll } from "./follow-scroll";

function scroller(height: number, client = 100) {
  const node = document.createElement("div");
  let scrollHeight = height;
  Object.defineProperty(node, "scrollHeight", { get: () => scrollHeight });
  Object.defineProperty(node, "clientHeight", { get: () => client });
  document.body.appendChild(node);
  return {
    node,
    grow(by: number) {
      scrollHeight += by;
      node.appendChild(document.createElement("p"));
    },
    userScrollTo(top: number) {
      node.scrollTop = top;
      node.dispatchEvent(new Event("scroll"));
    },
  };
}

const flush = () => new Promise((r) => setTimeout(r, 0));

describe("followScroll", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
  });

  it("starts at the bottom and follows new content", async () => {
    const s = scroller(500);
    followScroll(s.node, "a");
    expect(s.node.scrollTop).toBe(500);
    s.grow(200);
    await flush();
    expect(s.node.scrollTop).toBe(700);
  });

  it("stops following once the user scrolls up, resumes at the bottom", async () => {
    const s = scroller(500);
    followScroll(s.node, "a");
    s.userScrollTo(100);
    s.grow(200);
    await flush();
    expect(s.node.scrollTop).toBe(100);
    s.userScrollTo(600);
    s.grow(50);
    await flush();
    expect(s.node.scrollTop).toBe(750);
  });

  it("re-pins when the key changes", async () => {
    const s = scroller(500);
    const action = followScroll(s.node, "a");
    s.userScrollTo(0);
    action!.update!("b");
    expect(s.node.scrollTop).toBe(500);
    s.grow(100);
    await flush();
    expect(s.node.scrollTop).toBe(600);
  });

  it("stops observing after destroy", async () => {
    const s = scroller(500);
    const action = followScroll(s.node, "a");
    action!.destroy!();
    s.node.scrollTop = 0;
    s.grow(100);
    await flush();
    expect(s.node.scrollTop).toBe(0);
  });
});
