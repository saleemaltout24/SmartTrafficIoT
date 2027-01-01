import { expect, test } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { Analytics } from "@analytics";
import type { AnalyticsProps } from "../../shared/analytics";
import type { Frame, Map, StreamMessage } from "../../shared/types";
import frames from "../../../tests/v2/fixtures/frames.json";
import network from "../../../tests/v2/fixtures/map.json";
import stream from "../../../tests/v2/fixtures/ws.json";

test("WP-04 can mount the isolated Analytics seam", () => {
  const props: AnalyticsProps = { loading: true, error: null, comparison: null };
  expect(renderToStaticMarkup(<Analytics {...props} />)).toContain("Loading");
});

test("map, confirmation and stream agree without a running backend", () => {
  const map: Map = network;
  const data = frames as Frame[];
  const events = stream as StreamMessage[];
  expect(map.junctions[0].lanes).toHaveLength(24);
  expect(data[2].statuses[0].plan.signals).toBe("GGGrrrrrrrrr");
  expect(events[2]).toEqual({ v: 2, type: "frame", data: data[2] });
  expect(events[0]).toEqual(events[1]);
  expect(events.at(-1)?.type).toBe("finished");
});
