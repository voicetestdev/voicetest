import App from "./App.svelte";
import { mount } from "svelte";
import { configureApi } from "./lib/api";

configureApi({ client: "ui" });

const app = mount(App, {
  target: document.getElementById("app")!,
});

export default app;
