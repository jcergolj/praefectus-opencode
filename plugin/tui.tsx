/** @jsxImportSource @opentui/solid */
import { createSignal, Show } from "solid-js";
import bridge from "./tui.js";

export default {
  id: bridge.id,
  async setup(context) {
    const [counts, setCounts] = createSignal(new Map());
    const removeSlot = context.ui.slot({
      append: "prompt.footer.status",
      render: () => {
        const count = () => {
          const route = context.ui.router.current();
          return route.type === "session" ? counts().get(route.sessionID) ?? 0 : 0;
        };
        return <Show when={count()}>
          <text fg={context.theme.text.base}>
            {count()} background subagent{count() === 1 ? "" : "s"} running
          </text>
        </Show>;
      },
    });
    const stopBridge = await bridge.setup(context, setCounts);
    return async () => {
      removeSlot();
      await stopBridge();
    };
  },
};
