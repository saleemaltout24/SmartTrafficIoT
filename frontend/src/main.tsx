import { createRoot } from "react-dom/client";
import { VERSION } from "pixi.js";

createRoot(document.getElementById("root")!).render(
  <main>
    <h1>SmartTrafficIoT V2</h1>
    <p>Frontend scaffold · PixiJS {VERSION}</p>
  </main>,
);
