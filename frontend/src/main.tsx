import { createRoot } from "react-dom/client";
import { App } from "./app/App";
import "./app/styles.css";
import { openSource } from "./data/source";

const root = createRoot(document.getElementById("root")!);
void openSource().then(source => root.render(<App {...source} />));
