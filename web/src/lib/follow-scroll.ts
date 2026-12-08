import type { Action } from "svelte/action";

const PINNED_SLACK_PX = 24;

export const followScroll: Action<HTMLElement, unknown> = (node, key) => {
  let pinned = true;
  let current = key;

  const toBottom = () => {
    node.scrollTop = node.scrollHeight;
  };
  const onScroll = () => {
    pinned = node.scrollHeight - node.scrollTop - node.clientHeight <= PINNED_SLACK_PX;
  };
  const observer = new MutationObserver(() => {
    if (pinned) toBottom();
  });

  node.addEventListener("scroll", onScroll, { passive: true });
  observer.observe(node, { childList: true, subtree: true, characterData: true });
  toBottom();

  return {
    update(next) {
      if (next === current) return;
      current = next;
      pinned = true;
      toBottom();
    },
    destroy() {
      node.removeEventListener("scroll", onScroll);
      observer.disconnect();
    },
  };
};
