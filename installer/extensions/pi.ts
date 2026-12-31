import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { matchesKey, truncateToWidth } from "@earendil-works/pi-tui";
import { registerVoice } from "@TARGET@/harness.mjs";

export default function (pi: ExtensionAPI) {
  registerVoice(pi, "Pi", matchesKey, truncateToWidth);
}
