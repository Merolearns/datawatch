import { devices } from "@playwright/test";
import { withGuidepup } from "@guidepup/playwright";

// NVDA+Chromium on Windows, VoiceOver+WebKit (Desktop Safari) on
// macOS. Linux = Orca+Chromium PARTIAL evidence only (A226) — an
// Orca pass never closes the NVDA/VoiceOver spoken-proof gap.
// Node >=24 required: @guidepup/guidepup 0.41.0 and
// @guidepup/setup 0.30.0 both declare engines node>=24 (A226
// install smoke; workflows previously pinned 22).
const isWin = process.platform === "win32";
const isMac = process.platform === "darwin";
export default withGuidepup({
  timeout: 5 * 60 * 1000,
  retries: 0,
  workers: 1,
  reporter: [["list"]],
  projects: [
    {
      name: isWin ? "nvda-chrome" : isMac ? "voiceover-webkit" : "orca-chromium-PARTIAL",
      use: isMac ? { ...devices["Desktop Safari"] } : { ...devices["Desktop Chrome"] },
    },
  ],
});
