<script lang="ts">
  import type { Component } from "svelte";
  import type { LucideProps } from "@lucide/svelte";

  interface Props {
    icon: Component<LucideProps>;
    label?: string;
  }

  let { icon: Glyph, label }: Props = $props();
</script>

<Glyph
  size={16}
  strokeWidth={1.75}
  class="icon"
  aria-hidden={label ? undefined : "true"}
  aria-label={label}
  role={label ? "img" : undefined}
/>
