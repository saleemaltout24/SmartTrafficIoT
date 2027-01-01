import type { Congestion } from "./scene";

// Shared by the canvas and the legend so they cannot drift apart.
export const COLORS = {
  ground: "#262b30", road: "#3d454d", marking: "#c9d0d6", centre: "#d9a514",
  r: "#ff4b4b", y: "#ffc21a", G: "#21d04a",
  car: "#f1f4f6", glass: "#6b7782", ambulance: "#ffffff", cross: "#e11d2a", priority: "#5cc8ff",
  closed: "#ff4b4b", shut: "#15181b", focus: "#ffffff", text: "#f1f4f6",
};
/** One hue, darker to brighter with the queue. */
export const QUEUE: Record<Congestion, string> = { 0: COLORS.road, 1: "#72503a", 2: "#a85d2a", 3: "#ee6f22" };
