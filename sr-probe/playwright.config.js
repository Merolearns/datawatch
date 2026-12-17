import { devices } from "@playwright/test";
import { withGuidepup } from "@guidepup/playwright";

// D458: SR_BROWSER=firefox (NVDA+Firefox Windows / VoiceOver+Firefox
// macOS, both untried pairings), =chromium (NVDA/VO Chromium control),
// default macOS = VoiceOver+WebKit. Headed via Guidepup.
const isWin = process.platform === "win32";
const isMac = process.platform === "darwin";
const b = process.env.SR_BROWSER || "";
const device = b === "firefox" ? devices["Desktop Firefox"]
  : isMac && b !== "chromium" ? devices["Desktop Safari"]
  : devices["Desktop Chrome"];
const name = `${isWin ? "nvda" : isMac ? "voiceover" : "orca"}-${b || (isMac ? "webkit" : "chromium")}`;
export default withGuidepup({
  timeout: 5 * 60 * 1000,
  retries: 0,
  workers: 1,
  reporter: [["list"]],
  projects: [{ name, use: { ...device } }],
});
