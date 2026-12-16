import { devices } from "@playwright/test";
import { withGuidepup } from "@guidepup/playwright";

const isWin = process.platform === "win32";
export default withGuidepup({
  timeout: 5 * 60 * 1000,
  retries: 0,
  reporter: [["list"]],
  projects: [
    {
      name: isWin ? "nvda-chrome" : "voiceover-webkit",
      use: isWin ? { ...devices["Desktop Chrome"] } : { ...devices["Desktop Safari"] },
    },
  ],
});
