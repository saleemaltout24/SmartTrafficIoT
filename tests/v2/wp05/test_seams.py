import unittest

from tests.v2.foundation import fakes
from v2.shared import types
from v2.shared.validation import matches


class BackendSeams(unittest.TestCase):
    def test_store_and_api_without_coordinator(self):
        api, store = fakes.Api(), fakes.Store(":memory:")
        info = fakes.fixture("run")
        run = info["spec"]["run_id"]
        store.start(dict(info, state="running", ended_at=None), fakes.fixture("map"))
        api.start(":memory:", run)
        self.assertIsNone(store.latest(run))
        for frame in fakes.fixture("frames"):
            store.write(frame)
            snapshot = store.latest(run)
            self.assertTrue(matches(snapshot, types.Frame))
            api.committed(snapshot)
        self.assertEqual(api.committed.call_count, 18)
        request = {k: fakes.fixture("events")[0][k] for k in types.Request.__annotations__}
        api.drain.return_value = [request]
        self.assertTrue(matches(api.drain(), list[types.Request]))
        store.finish(info)
        api.close()
        store.close()
