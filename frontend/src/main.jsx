import React from "react";
import { createRoot } from "react-dom/client";
import App from "./App.jsx";
import { API_BASE } from "./api.js";
import { TEMPLATE_ORDER } from "./lib/format.js";
import "./index.css";

// Show only the templates the backend processes (config enabled_templates, e.g. IP Config for the demo).
// If the backend cannot be reached, keep the full list; the pages show their own connection errors.
async function start() {
  try {
    const response = await fetch(`${API_BASE}/api/config`);
    const categories = response.ok ? (await response.json()).categories : null;
    if (Array.isArray(categories) && categories.length) {
      const enabled = TEMPLATE_ORDER.filter((route) => categories.includes(route));
      TEMPLATE_ORDER.splice(0, TEMPLATE_ORDER.length, ...enabled);
    }
  } catch {
    // keep every template
  }
  createRoot(document.getElementById("root")).render(<App />);
}

start();
