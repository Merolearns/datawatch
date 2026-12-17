import { devices } from "@playwright/test";
import { withGuidepup } from "@guidepup/playwright";

// NVDA+Chromium on Windows, VoiceOver+WebKit (Desktop Safari) on
// macOS by default; SR_BROWSER=chromium on macOS = VoiceOver+Chromium
// headed (D402 untried pairing). Linux = Orca+Chromium PARTIAL only.
// Node >=24 required (guidepup 0.41.0 / setup 0.30.0 engines).
const isWin = process.platform === "win32";
const isMac = process.platform === "darwin";
const macChrome = isMac && process.env.SR_BROWSER === "chromium";
export default withGuidepup({
  timeout: 5 * 60 * 1000,
  retries: 0,
  workers: 1,
  reporter: [["list"]],
  projects: [
    {
      name: isWin ? "nvda-chrome" : macChrome ? "voiceover-chromium" : isMac ? "voiceover-webkit" : "orca-chromium-PARTIAL",
      use: isMac && !macChrome ? { ...devices["Desktop Safari"] } : { ...devices["Desktop Chrome"] },
    },
  ],
});
