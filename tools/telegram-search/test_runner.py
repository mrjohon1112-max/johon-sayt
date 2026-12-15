import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from aiohttp.test_utils import TestClient, TestServer
from telethon.errors import FloodWaitError
import runner

class FakeClient:
    def __init__(self):
        self.session = SimpleNamespace(save_entities=True)
        self.connected = False
        self.authorized = True
        self.bot = False
        self.calls = 0
        self.flood = False
    def is_connected(self): return self.connected
    async def connect(self): self.connected = True
    async def disconnect(self): self.connected = False
    async def is_user_authorized(self): return self.authorized
    async def get_me(self): return SimpleNamespace(bot=self.bot)
    async def __call__(self, _request):
        self.calls += 1
        if self.flood: raise FloodWaitError(request=None, capture=60)
        return SimpleNamespace(chats=[], results=[])

class RunnerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fake = FakeClient()
        with patch.dict(os.environ, {"TELEGRAM_API_ID": "1", "TELEGRAM_API_HASH": "test-value", "TELEGRAM_USER_SESSION": "test-value", "USERBOT_SHARED_SECRET": "test-value"}), patch.object(runner, "StringSession", return_value=None), patch.object(runner, "TelegramClient", return_value=self.fake):
            self.client = TestClient(TestServer(runner.create_app()))
            await self.client.start_server()
    async def asyncTearDown(self): await self.client.close()
    async def request(self): return await self.client.post("/snapshot", headers={"Authorization": "Bearer test-value"})
    async def test_unsigned_request_never_connects_account(self):
        response = await self.client.post("/snapshot")
        self.assertEqual(response.status, 401)
        self.assertFalse(self.fake.connected)
        self.assertEqual(self.fake.calls, 0)
    async def test_scans_three_words_once_and_caches(self):
        first = await self.request()
        self.assertEqual(first.status, 200)
        data = await first.json()
        self.assertEqual([x["keyword"] for x in data["lists"]], ["xbet", "melbet", "mostbet"])
        second = await self.request()
        self.assertEqual(await second.json(), data)
        self.assertEqual(self.fake.calls, 3)
    async def test_unauthorized_session_never_searches(self):
        self.fake.authorized = False
        self.assertEqual((await self.request()).status, 401)
        self.assertEqual(self.fake.calls, 0)
    async def test_bot_account_is_rejected(self):
        self.fake.bot = True
        self.assertEqual((await self.request()).status, 403)
        self.assertEqual(self.fake.calls, 0)
    async def test_flood_wait_blocks_subsequent_queries(self):
        self.fake.flood = True
        self.assertEqual((await self.request()).status, 429)
        self.assertEqual((await self.request()).status, 429)
        self.assertEqual(self.fake.calls, 1)

if __name__ == "__main__": unittest.main()