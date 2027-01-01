"""The limit of sign-in attempts: who waits, and where it is counted."""

import asyncio

import fakeredis
import pytest
from redis.exceptions import ConnectionError as ValkeyAwayError

from evenbeam.auth.attempts import AttemptLog, MemoryAttemptLog, ValkeyAttemptLog
from evenbeam.auth.throttle import LoginThrottle
from evenbeam.errors import TooManyAttemptsError

HOME = "10.0.0.1"


class AwayClient:
    """A Valkey that does not answer."""

    def pipeline(self, transaction: bool):
        raise ValkeyAwayError("away")

    async def _away(self, *_, **__):
        raise ValkeyAwayError("away")

    zrem = zrange = delete = _away

    async def aclose(self) -> None:
        pass


@pytest.fixture(params=["memory", "valkey", "away"])
def log(request) -> AttemptLog:
    if request.param == "memory":
        return MemoryAttemptLog()
    if request.param == "away":
        return ValkeyAttemptLog(AwayClient())
    return ValkeyAttemptLog(fakeredis.FakeAsyncRedis())


class TestWhoWaits:
    """The same rules for each place of the count."""

    @staticmethod
    async def refused(throttle: LoginThrottle, address: str, name: str) -> bool:
        try:
            await throttle.enter(address, name)
        except TooManyAttemptsError:
            return True
        return False

    def test_one_name_does_not_close_the_office(self, log):
        async def story():
            throttle = LoginThrottle(log, max_failures=3)
            for _ in range(3):
                await throttle.enter(HOME, "ece")
            assert await self.refused(throttle, HOME, "ece")
            assert not await self.refused(throttle, HOME, "deniz")

        asyncio.run(story())

    def test_many_names_from_one_address_stop(self, log):
        async def story():
            throttle = LoginThrottle(log, max_failures=1)
            for number in range(throttle.WIDE):
                await throttle.enter(HOME, f"user{number}")
            assert await self.refused(throttle, HOME, "deniz")

        asyncio.run(story())

    def test_one_name_from_many_addresses_stops(self, log):
        async def story():
            throttle = LoginThrottle(log, max_failures=1)
            for number in range(throttle.WIDE):
                await throttle.enter(f"10.0.1.{number}", "ece")
            assert await self.refused(throttle, "10.0.2.1", "Ece")

        asyncio.run(story())

    def test_attempts_at_the_same_moment_do_not_pass_together(self, log):
        async def story():
            throttle = LoginThrottle(log, max_failures=5)
            answers = await asyncio.gather(
                *(self.refused(throttle, HOME, "ece") for _ in range(40))
            )
            assert answers.count(False) <= 5

        asyncio.run(story())

    def test_a_sign_in_clears_the_count_of_the_name_here(self, log):
        async def story():
            throttle = LoginThrottle(log, max_failures=2)
            await throttle.enter(HOME, "ece")
            attempt = await throttle.enter(HOME, "ece")
            await throttle.succeeded(HOME, "ece", attempt)
            for _ in range(2):
                assert not await self.refused(throttle, HOME, "ece")

        asyncio.run(story())

    def test_a_refused_attempt_does_not_make_the_wait_longer(self, log):
        async def story():
            throttle = LoginThrottle(log, max_failures=1, window_s=0.4)
            await throttle.enter(HOME, "ece")
            await asyncio.sleep(0.25)
            assert await self.refused(throttle, HOME, "ece")
            await asyncio.sleep(0.2)
            assert not await self.refused(throttle, HOME, "ece")

        asyncio.run(story())

    def test_a_new_password_forgets_every_attempt_of_the_name(self, log):
        async def story():
            throttle = LoginThrottle(log, max_failures=1)
            await throttle.enter(HOME, "ece")
            await throttle.enter("10.0.0.2", "ece")
            await throttle.forget("Ece")
            assert not await self.refused(throttle, HOME, "ece")
            assert not await self.refused(throttle, "10.0.0.2", "ece")

        asyncio.run(story())


class TestSharedCount:
    def test_a_restart_and_a_second_process_keep_the_count(self):
        async def story():
            server = fakeredis.FakeServer()

            def process() -> LoginThrottle:
                client = fakeredis.FakeAsyncRedis(server=server)
                return LoginThrottle(ValkeyAttemptLog(client), max_failures=2)

            await process().enter(HOME, "ece")
            await process().enter(HOME, "ece")
            with pytest.raises(TooManyAttemptsError):
                await process().enter(HOME, "ece")

        asyncio.run(story())

    def test_valkey_holds_no_name_and_no_address_and_forgets(self):
        async def story():
            client = fakeredis.FakeAsyncRedis()
            throttle = LoginThrottle(ValkeyAttemptLog(client))
            await throttle.enter("203.0.113.77", "ayse.yilmaz")
            keys = await client.keys("*")
            held = b" ".join(
                [*keys, *[e for k in keys for e in await client.zrange(k, 0, -1)]]
            )
            assert b"203.0.113" not in held and b"ayse" not in held
            assert all([0 < await client.ttl(key) <= 301 for key in keys])

        asyncio.run(story())
