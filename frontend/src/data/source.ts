import { ApiClient } from "./api";
import { LiveClient } from "./live";

export interface Source { api: ApiClient; live: LiveClient; mock: boolean }

/** The real server unless the page is opened with ?mock. Mock code loads only on request. */
export async function openSource(search = window.location.search): Promise<Source> {
  if (!new URLSearchParams(search).has("mock")) {
    const api = new ApiClient();
    return { api, live: new LiveClient(api), mock: false };
  }
  const { MockBackend } = await import("../mock/backend");
  const backend = new MockBackend();
  const api = new ApiClient(backend.fetch);
  return { api, live: new LiveClient(api, backend.openSocket), mock: true };
}
