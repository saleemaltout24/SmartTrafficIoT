// PixiJS drawing of the intersection. World units are metres with north up the screen; the
// container scales them, so a resize or zoom never rebuilds the geometry.
import { Application, Container, Graphics, GraphicsContext, Text } from "pixi.js";
import type { Frame, Junction, Lane, Map as NetworkMap, Road } from "../../shared/types";
import { ROAD } from "../app/describe";
import { COLORS, QUEUE } from "./colors";
import { connector, dashes, direction, fromEnd, hull, offset, project, type Point, type Projection } from "./geometry";
import {
  AMBULANCE, CAR, closedLanes, congestion, interpolate, lampOf, pick, priorityVehicles, type Drawn, type Target,
} from "./scene";

const TICK_MS = 1000;
const POINTER_REACH_PX = 12;
const ROADS: Road[] = ["N", "E", "S", "W"];

/** Pixi's y axis points down. */
const flip = (line: Point[]) => line.map(([x, y]) => ({ x, y: -y }));
const indexOf = (laneId: string) => Number(laneId.slice(-1));

export class IntersectionMap {
  private readonly app = new Application();
  private readonly world = new Container();
  private readonly statics = new Graphics();
  private readonly queues = new Graphics();
  private readonly markings = new Graphics();
  private readonly signals = new Graphics();
  private readonly cars = new Container();
  private readonly overlay = new Graphics();
  private readonly labels = new Container();
  private readonly sprites = new Map<string, Graphics>();
  private readonly shapes = { normal: carShape(), ambulance: ambulanceShape() };
  private readonly still = window.matchMedia("(prefers-reduced-motion: reduce)");
  private readonly resizer = new ResizeObserver(() => this.layout());

  private frame: Frame | null = null;
  private previous: Frame | null = null;
  private frameAt = 0;
  private drawn: Drawn[] = [];
  private target: Target | null = null;
  private zoom = 1;
  private view: Projection;

  private constructor(private readonly host: HTMLElement, private readonly map: NetworkMap) {
    this.view = project(map.bounds, 1, 1);
  }

  static async create(host: HTMLElement, map: NetworkMap): Promise<IntersectionMap> {
    const view = new IntersectionMap(host, map);
    const { app, world } = view;
    await app.init({
      width: host.clientWidth || 1, height: host.clientHeight || 1, background: COLORS.ground,
      antialias: true, autoDensity: true, resolution: Math.min(window.devicePixelRatio || 1, 2),
      autoStart: false, preference: ["webgl", "canvas"],
    });
    host.append(app.canvas);
    world.addChild(view.statics, view.queues, view.markings, view.signals, view.cars, view.overlay);
    app.stage.addChild(world, view.labels);
    view.drawRoads();
    app.ticker.add(() => view.animate());
    view.resizer.observe(host);
    view.layout();
    return view;
  }

  show(frame: Frame, previous: Frame | null): void {
    if (frame === this.frame) return;
    this.frame = frame;
    this.previous = previous;
    this.frameAt = performance.now();
    this.drawState();
    this.app.ticker.start();
  }

  setZoom(zoom: number): void {
    this.zoom = zoom;
    this.layout();
  }

  focus(target: Target | null): void {
    this.target = target;
    this.refresh();
  }

  /** What lies under a point given in CSS pixels from the canvas corner. */
  at(x: number, y: number): Target | null {
    return pick(this.view.toWorld([x, y]), this.drawn, this.map, POINTER_REACH_PX / this.view.scale);
  }

  destroy(): void {
    this.resizer.disconnect();
    this.app.destroy({ removeView: true }, { children: true });
    this.shapes.normal.destroy();
    this.shapes.ambulance.destroy();
  }

  private layout(): void {
    const { clientWidth: width, clientHeight: height } = this.host;
    if (!width || !height) return;
    this.app.renderer.resize(width, height);
    this.view = project(this.map.bounds, width, height, this.zoom);
    const [x, y] = this.view.toScreen([0, 0]);
    this.world.position.set(x, y);
    this.world.scale.set(this.view.scale);
    this.drawLabels();
    this.refresh();
  }

  private animate(): void {
    const t = this.refresh();
    // Nothing moves once the newest positions are reached, except the ring on an ambulance.
    const pulsing = !this.still.matches && this.drawn.some(v => v.kind === "ambulance")
      && performance.now() - this.frameAt < 2 * TICK_MS;
    if (t === 1 && !pulsing) this.app.ticker.stop();
  }

  private refresh(): number {
    if (!this.frame) {
      this.app.render();
      return 1;
    }
    const t = this.still.matches ? 1 : Math.min(1, (performance.now() - this.frameAt) / TICK_MS);
    this.drawn = interpolate(this.previous, this.frame, t);
    this.drawVehicles();
    this.app.render();
    return t;
  }

  private drawRoads(): void {
    const { statics, markings } = this;
    for (const junction of this.map.junctions) {
      const corners: Point[] = [];
      for (const lane of junction.lanes) {
        statics.poly(flip(band(lane.shape, lane.width_m + 0.1))).fill(COLORS.road);
        const edge = lane.id.includes(".in.") ? lane.shape.slice(-2) : lane.shape.slice(0, 2);
        const end = lane.id.includes(".in.") ? 1 : 0;
        corners.push(offset(edge, lane.width_m / 2 + 0.05)[end], offset(edge, -lane.width_m / 2 - 0.05)[end]);
      }
      statics.poly(flip(hull(corners))).fill(COLORS.road);
      for (const lane of junction.lanes) this.drawMarkings(markings, junction, lane);
    }
  }

  private drawMarkings(g: Graphics, junction: Junction, lane: Lane): void {
    const k = indexOf(lane.id);
    const line = (points: Point[], width: number, color: string, alpha = 1) => {
      const [first, ...rest] = flip(points);
      g.moveTo(first.x, first.y);
      for (const p of rest) g.lineTo(p.x, p.y);
      g.stroke({ width, color, alpha });
    };
    const left = offset(lane.shape, lane.width_m / 2);
    if (k === 2) line(left, 0.3, COLORS.centre);
    else for (const dash of dashes(left, 3, 5)) line(dash, 0.2, COLORS.marking, 0.6);
    if (k === 0) line(offset(lane.shape, -lane.width_m / 2), 0.25, COLORS.marking, 0.8);
    const link = junction.links.find(l => l.from_lane === lane.id);
    if (!link) return;
    line(across(lane, 0), 0.5, COLORS.marking);
    const { at, along } = fromEnd(lane.shape, 12);
    const place = ([right, ahead]: Point): Point =>
      [at[0] + along[1] * right + along[0] * ahead, at[1] - along[0] * right + along[1] * ahead];
    const turn = { R: 1, T: 0, L: -1 }[link.id.slice(-1)]!;
    const bend = turn ? [[0, 0], [0, 4], [turn * 0.7, 4.6]] : [[0, 0], [0, 4.8]];
    line(bend.map(place), 0.35, COLORS.marking, 0.75);
    const head = turn ? [[turn * 0.5, 5.5], [turn * 1.35, 4.9], [turn * 0.75, 3.7]] : [[-0.7, 4.6], [0, 6.2], [0.7, 4.6]];
    g.poly(flip(head.map(place))).fill({ color: COLORS.marking, alpha: 0.75 });
  }

  /** Lanes, lamps and closures change only when a new frame is confirmed. */
  private drawState(): void {
    const frame = this.frame!;
    const closed = closedLanes(frame);
    const samples = new Map(frame.observations.flatMap(o => o.samples).map(s => [s.lane_id, s]));
    const { queues, signals } = this;
    queues.clear();
    signals.clear();
    for (const junction of this.map.junctions) {
      const shapes = new Map(junction.lanes.map(l => [l.id, l.shape]));
      for (const link of junction.links) {
        const lamp = lampOf(frame, junction, link.from_lane);
        if (lamp !== "G" && lamp !== "y") continue;
        const [inbound, outbound] = [shapes.get(link.from_lane)!, shapes.get(link.to_lane)!];
        const path = [inbound.at(-1)!, ...connector(inbound, outbound), outbound[0]];
        signals.poly(flip(path), false).stroke({ width: 0.9, color: COLORS[lamp], alpha: 0.55 });
        const { at, along } = fromEnd(path, 0);
        const side = (right: number, ahead: number): Point =>
          [at[0] + along[1] * right + along[0] * ahead, at[1] - along[0] * right + along[1] * ahead];
        signals.poly(flip([side(-1.2, 0), side(0, 2.4), side(1.2, 0)])).fill({ color: COLORS[lamp], alpha: 0.8 });
      }
      for (const lane of junction.lanes) {
        if (closed.has(lane.id)) this.drawClosure(lane);
        const sample = samples.get(lane.id);
        const level = sample ? congestion(sample, lane.length_m) : 0;
        if (level && !closed.has(lane.id)) queues.poly(flip(band(lane.shape, lane.width_m))).fill(QUEUE[level]);
        const lamp = lampOf(frame, junction, lane.id);
        if (lamp) {
          signals.poly(flip([...across(lane, -0.3), ...across(lane, -2.5).reverse()])).fill("#14181b");
          signals.poly(flip([...across(lane, -0.6, 0.35), ...across(lane, -2.2, 0.35).reverse()])).fill(COLORS[lamp]);
        }
      }
    }
    this.drawLabels();
  }

  private drawClosure(lane: Lane): void {
    this.signals.poly(flip(band(lane.shape, lane.width_m))).fill(COLORS.shut);
    for (let back = 5; back < lane.length_m; back += 8) {
      const { at: [x, y] } = fromEnd(lane.shape, back);
      for (const d of [1, -1]) {
        this.signals.moveTo(x - 1.1, -y - 1.1 * d).lineTo(x + 1.1, -y + 1.1 * d).stroke({ width: 0.8, color: COLORS.closed });
      }
    }
  }

  private drawVehicles(): void {
    const { overlay, sprites } = this;
    const priority = priorityVehicles(this.frame!);
    const beat = this.still.matches ? 0 : (performance.now() % 1000) / 1000;
    const seen = new Set<string>();
    overlay.clear();
    for (const v of this.drawn) {
      seen.add(v.id);
      let sprite = sprites.get(v.id);
      if (!sprite) {
        sprite = new Graphics(this.shapes[v.kind]);
        sprites.set(v.id, sprite);
        this.cars.addChild(sprite);
      }
      sprite.position.set(v.x, -v.y);
      sprite.rotation = (v.heading * Math.PI) / 180;
      sprite.alpha = v.alpha;
      const focused = this.target?.type === "vehicle" && this.target.id === v.id;
      if (v.kind !== "ambulance" && !focused) continue;
      const half = (v.kind === "ambulance" ? AMBULANCE : CAR).length / 2;
      const [x, y] = [v.x - Math.sin(sprite.rotation) * half, -v.y + Math.cos(sprite.rotation) * half];
      if (v.kind === "ambulance") overlay.circle(x, y, 5).stroke({ width: 0.7, color: COLORS.priority });
      if (priority.has(v.id)) {
        overlay.circle(x, y, 5 + 5 * beat).stroke({ width: 0.9, color: COLORS.priority, alpha: 1 - beat });
      }
      if (focused) overlay.circle(x, y, 4.2).stroke({ width: 0.6, color: COLORS.focus });
    }
    for (const [id, sprite] of sprites) {
      if (seen.has(id)) continue;
      sprite.destroy();
      sprites.delete(id);
    }
    if (this.target?.type === "lane") {
      const lane = this.map.junctions.flatMap(j => j.lanes).find(l => l.id === this.target!.id);
      if (lane) overlay.poly(flip(band(lane.shape, lane.width_m))).stroke({ width: 0.5, color: COLORS.focus });
    }
  }

  /** Road names and queue totals, in screen pixels so they stay readable at any size. */
  private drawLabels(): void {
    for (const old of this.labels.removeChildren()) old.destroy();
    const reach = Math.min(this.host.clientWidth, this.host.clientHeight) / 2 / this.view.scale;
    for (const junction of this.map.junctions) {
      const samples = this.frame?.observations.find(o => o.junction_id === junction.id)?.samples ?? [];
      for (const road of ROADS) {
        const lane = junction.lanes.find(l => l.id === `${junction.id}.${road}.in.0`);
        if (!lane) continue;
        const queued = samples.filter(s => s.lane_id.startsWith(`${junction.id}.${road}.`))
          .reduce((sum, s) => sum + s.queue, 0);
        const { at, along } = fromEnd(lane.shape, Math.min(lane.length_m - 22, Math.max(6, reach * 0.78 - 13)));
        const outward = [along[1], -along[0]]; // Right of travel is the kerb side.
        const text = new Text({
          text: `${ROAD[road]}\n${queued} queued`,
          style: { fontFamily: ["Bahnschrift", "DIN Alternate", "Segoe UI", "sans-serif"], fontSize: 14, lineHeight: 17, fill: COLORS.text },
        });
        text.anchor.set(0.5 - 0.5 * outward[0], 0.5 + 0.5 * outward[1]);
        const [x, y] = this.view.toScreen([at[0] + outward[0] * 4, at[1] + outward[1] * 4]);
        text.position.set(Math.round(x), Math.round(y));
        this.labels.addChild(text);
      }
    }
  }
}

/** Outline of a strip along a line. */
const band = (line: Point[], width: number): Point[] =>
  [...offset(line, width / 2), ...offset(line, -width / 2).reverse()];

/** Segment across a lane, `back` metres before its end. Negative lies inside the junction. */
function across(lane: Lane, back: number, inset = 0): Point[] {
  const end = lane.shape.at(-1)!;
  const along = direction(lane.shape.at(-2)!, end);
  const half = lane.width_m / 2 - inset;
  const [x, y] = [end[0] - along[0] * back, end[1] - along[1] * back];
  return [[x - along[1] * half, y + along[0] * half], [x + along[1] * half, y - along[0] * half]];
}

// Both point up the screen with the front bumper at the origin.
function carShape(): GraphicsContext {
  const { length, width } = CAR;
  return new GraphicsContext()
    .roundRect(-width / 2, 0, width, length, 0.6).fill(COLORS.car)
    .rect(-width / 2 + 0.3, 1.2, width - 0.6, 0.9).fill(COLORS.glass)
    .rect(-width / 2 + 0.3, length - 1, width - 0.6, 0.5).fill(COLORS.glass);
}

function ambulanceShape(): GraphicsContext {
  const { length, width } = AMBULANCE;
  return new GraphicsContext()
    .roundRect(-width / 2, 0, width, length, 0.5).fill(COLORS.ambulance)
    .rect(-width / 2 + 0.3, 0.9, width - 0.6, 0.8).fill(COLORS.glass)
    .rect(-width / 2, 2, width, 0.5).fill(COLORS.priority)
    .rect(-0.35, 3, 0.7, 2.6).fill(COLORS.cross)
    .rect(-1, 3.95, 2, 0.7).fill(COLORS.cross);
}
