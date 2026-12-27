import React from "react";
import { createRoot } from "react-dom/client";

createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <main style={{ fontFamily: "system-ui, sans-serif", padding: "2rem" }}>
      <h1>TrialForge</h1>
      <p>From Digital Protocols to Structured Clinical Studies.</p>
    </main>
  </React.StrictMode>,
);
