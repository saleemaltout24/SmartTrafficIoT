import { expect, test } from "vitest";
import type { Event, Frame, Sample } from "../../shared/types";
import { dashes, distanceTo, fromEnd, hull, offset, project } from "../../src/map/geometry";
import { describe } from "../../src/map/MapView";
import { closedLanes, congestion, interpolate, lampOf, pick, priorityVehicles } from "../../src/map/scene";
import eventsJson from "../../../tests/v2/fixtures/events.json";
import framesJson from "../../../tests/v2/fixtures/frames.json";
import network from "../../../tests/v2/fixtures/map.json";

const frames = framesJson as Frame[];
const events = eventsJson as Event[];
const [junction] = network.junctions;
const near = (p: number[], q: number[]) => p.forEach((v, i) => expect(v).toBeCloseTo(q[i], 6));

test("the map keeps its shape, is centred and has north at the top", () => {
  const view = project(network.bounds, 900, 500);
  expect(view.scale).toBe(2.5); // 500 px / 200 m: the short side decides.
  near(view.toScreen([0, 0]), [450, 250]);
  near(view.toScreen([0, 100]), [450, 0]);
  near(view.toScreen([100, 0]), [700, 250]);
  near(view.toWorld(view.toScreen([-4.8, 13.6])), [-4.8, 13.6]);
  expect(project(network.bounds, 900, 500, 2).toScreen([0, 0])).toEqual([450, 250]);
  near(project([0, 0, 400, 100], 400, 400).toScreen([0, 0]), [0, 250]);
});

test("vehicles move between adjacent frames and never beyond them", () => {
  const y = (t: number) => interpolate(frames[2], frames[3], t)[0].y;
  expect([y(0), y(0.5), y(1)]).toEqual([2, -4, -10]);
  // After a gap the client passes no previous frame, so cars appear where they are.
  expect(interpolate(null, frames[9], 0)[0]).toMatchObject({ id: "carN", y: -82, alpha: 1 });
  // carE first appears in frame 10: it fades in without moving. Frame 11 drops carN.
  expect(interpolate(frames[9], frames[10], 0.25)[0]).toMatchObject({ id: "carE", x: 14, y: 4.8, alpha: 0.25 });
  expect(interpolate(frames[10], frames[11], 0).map(v => v.id)).toEqual(["carE"]);
});

test("headings take the short way round north", () => {
  const facing = (heading_deg: number): Frame => ({ ...frames[3], vehicles: [{ ...frames[3].vehicles[0], heading_deg }] });
  const at = (a: number, b: number) => interpolate(facing(a), facing(b), 0.5)[0].heading;
  expect([at(350, 10), at(10, 350), at(90, 180)]).toEqual([0, 0, 135]);
});

test("lamps follow the confirmed signal string for all twelve approaches", () => {
  const lamps = (tick: number) => junction.links.map(l => lampOf(frames[tick], junction, l.from_lane)).join("");
  for (const tick of [0, 2, 12, 15, 17]) expect(lamps(tick)).toBe(frames[tick].statuses[0].plan.signals);
  expect(lampOf(frames[2], junction, "J01.N.out.0")).toBeNull();
});

test("congestion grows with the stopped share of the lane", () => {
  const level = (queue: number) => congestion({ queue } as Sample, 86.4);
  expect([0, 1, 2, 3, 6, 7, 11].map(level)).toEqual([0, 1, 1, 2, 2, 3, 3]);
});

test("only active events close lanes or mark a priority ambulance", () => {
  const during = (state: string, kind: string): Frame => ({ ...frames[0], events: [events.find(e => e.state === state && e.kind === kind)!] });
  expect([...closedLanes(during("active", "blockage"))]).toEqual(["J01.N.in.1"]);
  expect(closedLanes(during("scheduled", "blockage")).size).toBe(0);
  expect(closedLanes(during("cleared", "blockage")).size).toBe(0);
  expect([...priorityVehicles(during("active", "ambulance"))]).toEqual(["em1"]);
  expect(priorityVehicles(during("passed", "ambulance")).size).toBe(0);
});

test("pointing finds the vehicle first, then its lane, then nothing", () => {
  const cars = interpolate(null, frames[1], 1); // Front bumper at (-4.8, 14), facing south.
  expect(pick([-4.8, 16.5], cars, network, 1)).toEqual({ type: "vehicle", id: "carN" });
  expect(pick([-4.8, 60], cars, network, 1)).toEqual({ type: "lane", id: "J01.N.in.1" });
  expect(pick([60, 60], cars, network, 1)).toBeNull();
  for (const lane of junction.lanes) {
    const middle = [0, 1].map(axis => (lane.shape[0][axis] + lane.shape[1][axis]) / 2);
    expect(pick(middle, [], network, 1)?.id).toBe(lane.id);
  }
});

test("details are readable and disappear with the vehicle", () => {
  expect(describe({ type: "vehicle", id: "carN" }, frames[2], network)).toBe("Vehicle carN: 43 km/h, waited 0:02 in total, crossing the junction");
  expect(describe({ type: "vehicle", id: "carN" }, frames[11], network)).toBeNull();
  const closed = { ...frames[10], events: [events.find(e => e.state === "active" && e.kind === "blockage")!] };
  expect(describe({ type: "lane", id: "J01.N.in.1" }, closed, network))
    .toBe("North approach, middle lane (closed): signal green, 0 vehicles, 0 queued (flowing), longest wait 0:00");
  expect(describe({ type: "lane", id: "J01.S.out.1" }, frames[10], network)).toBe("South exit, middle lane: 1 vehicle leaving");
});

test("geometry helpers", () => {
  const north = [[0, 0], [0, 10]];
  expect(offset(north, 2)).toEqual([[-2, 0], [-2, 10]]);
  expect(fromEnd(north, 3)).toEqual({ at: [0, 7], along: [0, 1] });
  expect(fromEnd([[0, 0], [0, 10], [5, 10]], 7).at).toEqual([0, 8]);
  expect(dashes(north, 3, 5)).toEqual([[[0, 0], [0, 3]], [[0, 8], [0, 10]]]);
  expect(distanceTo([3, 14], north)).toBe(5);
  expect(hull([[0, 0], [2, 0], [1, 1], [2, 2], [0, 2], [1, 0]])).toHaveLength(4);
});
