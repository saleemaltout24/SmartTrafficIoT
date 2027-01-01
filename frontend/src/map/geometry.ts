// Plain geometry in SUMO metres (east, north). No drawing and no browser APIs.
export type Point = number[];

export const direction = (from: Point, to: Point): Point => {
  const length = Math.hypot(to[0] - from[0], to[1] - from[1]) || 1;
  return [(to[0] - from[0]) / length, (to[1] - from[1]) / length];
};

/** Curve across the junction from the end of one lane to the start of another, ends excluded. */
export function connector(inbound: Point[], outbound: Point[]): Point[] {
  const a = inbound.at(-1)!;
  const d = outbound[0];
  const pull = 0.55 * Math.hypot(d[0] - a[0], d[1] - a[1]);
  const [u, w] = [direction(inbound.at(-2)!, a), direction(d, outbound[1])];
  const b = [a[0] + u[0] * pull, a[1] + u[1] * pull];
  const c = [d[0] - w[0] * pull, d[1] - w[1] * pull];
  return Array.from({ length: 15 }, (_, i) => {
    const t = (i + 1) / 16;
    const weights = [(1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t ** 2 * (1 - t), t ** 3];
    return [0, 1].map(axis => [a, b, c, d].reduce((sum, p, k) => sum + weights[k] * p[axis], 0));
  });
}

/** The same line shifted sideways. Positive is left of travel. */
export const offset = (line: Point[], left: number): Point[] => line.map((p, i) => {
  const [x, y] = direction(line[Math.max(0, i - 1)], line[Math.min(line.length - 1, i + 1)]);
  return [p[0] - y * left, p[1] + x * left];
});

/** Point and travel direction a given distance back from the end of a line. */
export function fromEnd(line: Point[], distance: number): { at: Point; along: Point } {
  let left = distance;
  for (let i = line.length - 1; i > 0; i--) {
    const [a, b] = [line[i - 1], line[i]];
    const length = Math.hypot(b[0] - a[0], b[1] - a[1]);
    const along = direction(a, b);
    if (left <= length || i === 1) return { at: [b[0] - along[0] * left, b[1] - along[1] * left], along };
    left -= length;
  }
  return { at: line[0], along: [0, 1] };
}

export function dashes(line: Point[], on: number, off: number): Point[][] {
  return line.slice(1).flatMap((b, i) => {
    const a = line[i];
    const [x, y] = direction(a, b);
    const length = Math.hypot(b[0] - a[0], b[1] - a[1]);
    return Array.from({ length: Math.ceil(length / (on + off)) }, (_, k) => {
      const [from, to] = [k * (on + off), Math.min(length, k * (on + off) + on)];
      return [[a[0] + x * from, a[1] + y * from], [a[0] + x * to, a[1] + y * to]];
    });
  });
}

export const distanceTo = ([x, y]: Point, line: Point[]): number =>
  Math.min(...line.slice(1).map((b, i) => {
    const a = line[i];
    const [dx, dy] = [b[0] - a[0], b[1] - a[1]];
    const t = Math.max(0, Math.min(1, ((x - a[0]) * dx + (y - a[1]) * dy) / (dx * dx + dy * dy || 1)));
    return Math.hypot(x - a[0] - t * dx, y - a[1] - t * dy);
  }));

/** Convex outline around a set of points (monotone chain). */
export function hull(points: Point[]): Point[] {
  const sorted = [...points].sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const half = (input: Point[]) => input.reduce<Point[]>((chain, p) => {
    while (chain.length > 1) {
      const [a, b] = [chain.at(-2)!, chain.at(-1)!];
      if ((b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]) > 0) break;
      chain.pop();
    }
    return [...chain, p];
  }, []).slice(0, -1);
  return [...half(sorted), ...half(sorted.reverse())];
}

export interface Projection { scale: number; toScreen(p: Point): Point; toWorld(p: Point): Point }

/** CONTRACT.md §8: uniform scale, centred, north up. `zoom` magnifies about the centre. */
export function project([xmin, ymin, xmax, ymax]: number[], width: number, height: number, zoom = 1): Projection {
  const scale = Math.min(width / (xmax - xmin), height / (ymax - ymin)) * zoom;
  const [cx, cy] = [(xmin + xmax) / 2, (ymin + ymax) / 2];
  return {
    scale,
    toScreen: ([x, y]) => [width / 2 + scale * (x - cx), height / 2 - scale * (y - cy)],
    toWorld: ([x, y]) => [cx + (x - width / 2) / scale, cy - (y - height / 2) / scale],
  };
}
