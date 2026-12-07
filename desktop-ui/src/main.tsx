import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { MotionConfig } from "framer-motion";
import App from "./App";
import "./index.css";

// WebKitGTK (Tauri's Linux webview) composites `backdrop-filter` on the CPU and
// drops frames badly with a dozen blurred layers on screen. WebView2 on Windows
// does it on the GPU, so the switch only applies where it actually costs frames.
function detectPlatform(): "linux" | "windows" | "macos" | "unknown" {
  const agent = navigator.userAgent;
  if (/Linux/i.test(agent) && !/Android/i.test(agent)) return "linux";
  if (/Windows/i.test(agent)) return "windows";
  if (/Mac OS X|Macintosh/i.test(agent)) return "macos";
  return "unknown";
}

document.documentElement.dataset.platform = detectPlatform();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <MotionConfig reducedMotion="user">
      <App />
    </MotionConfig>
  </StrictMode>,
);