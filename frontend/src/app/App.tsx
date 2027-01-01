import { useEffect, useSyncExternalStore } from "react";
import type { Source } from "../data/source";
import { Analytics } from "../pages/Analytics";
import { EventForm } from "../pages/EventForm";
import { Events } from "../pages/Events";
import { Iot } from "../pages/Iot";
import { Live } from "../pages/Live";
import { notice } from "./describe";
import { useHistory } from "./history";
import { useRequests } from "./requests";
import { formatRoute, useRoute } from "./route";
import { defaultRun, useRuns } from "./runs";
import { Shell } from "./Shell";
import { Empty } from "./ui";

export function App({ api, live, mock }: Source) {
  const route = useRoute();
  const { runs, error, reload } = useRuns(api);
  const state = useSyncExternalStore(live.subscribe, live.getState);
  const { connection, frame, map, previous } = state;

  const history = useHistory(api, state);
  const requests = useRequests(api, state.runId);

  // The address holds the chosen run. Without one, fill in the default once runs are known.
  useEffect(() => {
    const fallback = route.runId === null && runs ? defaultRun(runs) : null;
    if (fallback) window.location.replace(formatRoute({ ...route, runId: fallback }));
  }, [route, runs]);
  useEffect(() => {
    live.select(route.runId);
    return () => live.stop();
  }, [live, route.runId]);
  // Show the new state in the run list as soon as a run ends.
  useEffect(() => {
    if (connection === "ended") reload();
  }, [connection, reload]);

  const page = () => {
    if (!runs && error) {
      return <Empty title="The traffic server is not running">
        <p>{error}. This page keeps trying and opens by itself once the server is up.</p>
        <p><button onClick={reload}>Try now</button> <a className="button" href="?mock">Open with mock data</a></p>
      </Empty>;
    }
    if (!runs) return <Empty title="Loading runs" />;
    // Compares finished runs, so it needs no live frame.
    // WP-05 merged? Import { Analytics as Comparison } from "@analytics" and pass it as View.
    if (route.page === "analytics") return <Analytics api={api} runs={runs} mock={mock} View={null} />;
    if (connection === "unknown_run") {
      return <Empty title="This run does not exist"><p>Choose another run from the list at the top.</p></Empty>;
    }
    if (!runs.length) {
      return <Empty title="No runs yet"><p>Start a run from the controller and it will appear here.</p></Empty>;
    }
    if (!frame || !map) return <Empty title="Waiting for the first update" />;
    if (route.page === "iot") return <Iot map={map} frame={frame} history={history} counts={state.counts} />;
    const form = <EventForm key={state.runId} state={state} map={map} requests={requests} />;
    if (route.page === "events") return <Events events={frame.events} form={form} />;
    return <Live map={map} frame={frame} previous={previous} history={history} outdated={notice(state) !== null} form={form} />;
  };

  return (
    <Shell route={route} runs={runs ?? []} state={state} mock={mock}
      onRun={runId => { window.location.hash = formatRoute({ ...route, runId }); }}>
      {page()}
    </Shell>
  );
}
