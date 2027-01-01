// The single-junction layout of CONTRACT.md §2, equal to the shared map fixture.
import type { Junction, Lane, Link, Map as NetworkMap, Road } from "../../shared/types";

export const ROADS: Road[] = ["N", "E", "S", "W"];
const TURNS = ["R", "T", "L"];
const EXIT_OFFSET = [3, 2, 1];
const EDGE = 100;
const STOP = 13.6;
const LANE_CENTRES = [8, 4.8, 1.6];

/** Rotate a point of the north arm clockwise onto arm `quarter`. */
function rotate([x, y]: number[], quarter: number): number[] {
  for (let i = 0; i < quarter; i++) [x, y] = [y, -x];
  return [x + 0, y + 0];
}

export function buildMap(id = "J01"): NetworkMap {
  const lanes: Lane[] = ROADS.flatMap((road, arm) => LANE_CENTRES.flatMap((centre, k) => {
    const lane = (direction: string, points: number[][]): Lane => ({
      id: `${id}.${road}.${direction}.${k}`, shape: points.map(p => rotate(p, arm)),
      width_m: 3.2, length_m: EDGE - STOP,
    });
    return [lane("in", [[-centre, EDGE], [-centre, STOP]]), lane("out", [[centre, STOP], [centre, EDGE]])];
  })).sort((a, b) => (a.id < b.id ? -1 : 1));
  const links: Link[] = ROADS.flatMap((road, arm) => TURNS.map((turn, k) => ({
    index: arm * 3 + k, id: `${id}.${road}.${turn}`, from_lane: `${id}.${road}.in.${k}`,
    to_lane: `${id}.${ROADS[(arm + EXIT_OFFSET[k]) % 4]}.out.${k}`,
  })));
  const arm = (index: number) => Math.floor(index / 3);
  const junction: Junction = {
    id, tls_id: id, lanes, links, conflicts: links.map(a => links.map(b => arm(a.index) !== arm(b.index))),
  };
  return { network_id: "single", bounds: [-EDGE, -EDGE, EDGE, EDGE], junctions: [junction] };
}
