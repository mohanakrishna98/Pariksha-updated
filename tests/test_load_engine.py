import asyncio
import unittest
from unittest.mock import patch

from engines.load import run_load_test


class LoadEngineTests(unittest.IsolatedAsyncioTestCase):
    async def test_run_load_test_respects_concurrency_limit(self):
        active = 0
        peak_active = 0

        async def fake_api_test(_test_data):
            nonlocal active, peak_active
            active += 1
            peak_active = max(peak_active, active)
            await asyncio.sleep(0)
            active -= 1
            return "SUCCESS", []

        with patch("engines.load.run_api_test", new=fake_api_test):
            status, logs = await run_load_test({}, virtual_users=6, concurrency=2)

        self.assertEqual(status, "SUCCESS")
        self.assertEqual(peak_active, 2)
        self.assertIn("Concurrency: 2", logs)


if __name__ == "__main__":
    unittest.main()
