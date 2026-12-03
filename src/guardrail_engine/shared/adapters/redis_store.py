"""The shared store on a Redis-compatible server (M7-10 step 5). Needs the ``shared`` extra.

**The check path awaits it**, over the asynchronous client; the synchronous client serves the
provider health, the probe and the few callers off that path.

**Every operation is one script**, so it is atomic, and **takes the time from the server**: the
copies' clocks don't agree. Numbers with a fraction go back as text, since a script's number
reply is cut to a whole one.

**A command that may have run is never sent again.** The client's own retries are turned off: a
call that timed out may have run, and counting is not idempotent. The one resend is the client
library's after ``NOSCRIPT`` (the server lost the script: a restart, a flush, a failover): it
loads the script and sends it again, and the first send ran nothing.

**The server must keep what it is given**: ``maxmemory-policy noeviction`` (an evicted counter
reads as nothing used) and persistence, so that a restart doesn't empty the day's and the month's
counts. Every key expires by itself once it can't matter, **except the operator's hold**, which
lasts until the operator changes it, and the one that says since when the run record is
complete.

**What is in it:** project ids, tenant ids, key ids, counts, and for the repeat counts a hash of
the guard point, tool, policy and the hash of the content. For runs (M6-04): the run and agent
ids, totals, the amount of each call not yet decided, and payees only as keyed hashes. **No
content.** A hash of a short
content can be guessed by trying candidates, so protect the server as you protect the database.

A key's name is ``<namespace>:<kind>:…``. The repeat and refusal keys of one tenant share a hash
tag. This adapter is written for one server (with replicas), not for a cluster.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from collections.abc import Sequence
from typing import Any
from urllib.parse import parse_qs, urlsplit

import redis
import redis.asyncio
from redis.asyncio.retry import Retry as AsyncRetry
from redis.backoff import NoBackoff
from redis.retry import Retry

from guardrail_engine.gateway.shared_health import (
    PROBE_CLAIMED,
    PROBE_NOT_DUE,
    PROBE_NOT_OPEN,
    SharedBreaker,
    SharedHold,
    SharedView,
)
from guardrail_engine.gateway.token_rate import RatePost, RatePosted, RateTake, RateTaken
from guardrail_engine.guard.refusal import RefusalConfig, Take
from guardrail_engine.guard.repeat import RepeatConfig, RepeatSlot
from guardrail_engine.guard.run_ledger import Snapshot
from guardrail_engine.shared.stores import SharedBackend

REQUESTS_TTL_S = 3 * 86_400
"""A day's count, kept past any Pacific day (25 hours at most)."""
SPEND_TTL_S = 62 * 86_400
"""A month's spend, kept past any month."""
HEALTH_TTL_S = 900
"""An open breaker that no copy has touched for this long is forgotten (each copy then goes by
its own calls again)."""
IDLE_MARGIN_MS = 60_000
MAX_BLOCK_TIMES = 100
"""The block times kept of one content: far above any threshold."""

_NOW = """
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000
local function num(value) return string.format('%.17g', value) end
"""

# KEYS: bucket. ARGV: operation, amount, rate a second, capacity.
_BUCKET = (
    _NOW
    + """
local op, amount = ARGV[1], tonumber(ARGV[2])
local rate, capacity = tonumber(ARGV[3]), tonumber(ARGV[4])
local held = redis.call('HMGET', KEYS[1], 'level', 'at')
local level, at = tonumber(held[1]) or capacity, tonumber(held[2]) or now
if now > at then
  level = math.min(capacity, level + (now - at) * rate)
  at = now
end
local answer = level
if op == 'acquire' then
  answer = 0
  if level + 0.001 >= amount then level = level - amount
  else answer = (amount - level) / rate end
elseif op == 'adjust' then
  level = math.min(capacity, math.max(-capacity, level - amount))
  answer = level
end
redis.call('HSET', KEYS[1], 'level', num(level), 'at', num(at))
-- Kept at least until a bucket in the deepest debt would be full: gone is the same as full.
redis.call('PEXPIRE', KEYS[1], math.ceil(2000 * capacity / rate) + tonumber(ARGV[5]))
return num(answer)
"""
)

# KEYS: counter. ARGV: seconds to keep it.
_COUNT = """
local count = redis.call('INCR', KEYS[1])
redis.call('EXPIRE', KEYS[1], ARGV[1])
return count
"""

# KEYS: spend. ARGV: amount (may be negative), seconds to keep it.
_SPEND = """
local total = math.max(0, (tonumber(redis.call('GET', KEYS[1])) or 0) + tonumber(ARGV[1]))
local text = string.format('%.17g', total)
redis.call('SET', KEYS[1], text, 'EX', ARGV[2])
return text
"""

# One admission step. KEYS: the limits' counters, then the buckets, then the spends.
# ARGV: the step as JSON: l the limits, d [amount, rate, capacity] of each bucket, s each spend's
# amount, i the idle margin, e seconds to keep a spend.
_TAKE = (
    _NOW
    + """
local step = cjson.decode(ARGV[1])
local values = {}
for i, limit in ipairs(step.l) do
  local value = tonumber(redis.call('GET', KEYS[i]) or 0)
  values[i] = num(value)
  if value >= limit then return {'over', i - 1, '0', values, {}} end
end
local first = #step.l
local levels = {}
local function keep(i, level, at, draw)
  local key = KEYS[first + i]
  redis.call('HSET', key, 'level', num(level), 'at', num(at))
  redis.call('PEXPIRE', key, math.ceil(2000 * draw[3] / draw[2]) + step.i)
end
for i, draw in ipairs(step.d) do
  local amount, rate, capacity = draw[1], draw[2], draw[3]
  local held = redis.call('HMGET', KEYS[first + i], 'level', 'at')
  local level, at = tonumber(held[1]) or capacity, tonumber(held[2]) or now
  if now > at then
    level = math.min(capacity, level + (now - at) * rate)
    at = now
  end
  if level + 0.001 < amount then
    keep(i, level, at, draw)
    return {'short', i - 1, num((amount - level) / rate), values, {}}
  end
  levels[i] = {level, at}
end
for i, draw in ipairs(step.d) do keep(i, levels[i][1] - draw[1], levels[i][2], draw) end
local totals = {}
for i, usd in ipairs(step.s) do
  local key = KEYS[first + #step.d + i]
  local total = math.max(0, (tonumber(redis.call('GET', key)) or 0) + usd)
  totals[i] = num(total)
  redis.call('SET', key, totals[i], 'EX', step.e)
end
return {'ok', 0, '0', values, totals}
"""
)

# One step of writes. KEYS: the counters, then the buckets, then the spends. ARGV: the step as
# JSON: c the number of counters, a [delta, rate, capacity] of each bucket, s each spend's
# amount, i the idle margin, r seconds to keep a count, e seconds to keep a spend.
_POST = (
    _NOW
    + """
local step = cjson.decode(ARGV[1])
local counts, totals = {}, {}
for i = 1, step.c do
  counts[i] = redis.call('INCR', KEYS[i])
  redis.call('EXPIRE', KEYS[i], step.r)
end
for i, move in ipairs(step.a) do
  local delta, rate, capacity = move[1], move[2], move[3]
  local key = KEYS[step.c + i]
  local held = redis.call('HMGET', key, 'level', 'at')
  local level, at = tonumber(held[1]) or capacity, tonumber(held[2]) or now
  if now > at then
    level = math.min(capacity, level + (now - at) * rate)
    at = now
  end
  level = math.min(capacity, math.max(-capacity, level - delta))
  redis.call('HSET', key, 'level', num(level), 'at', num(at))
  redis.call('PEXPIRE', key, math.ceil(2000 * capacity / rate) + step.i)
end
for i, usd in ipairs(step.s) do
  local key = KEYS[step.c + #step.a + i]
  local total = math.max(0, (tonumber(redis.call('GET', key)) or 0) + usd)
  totals[i] = num(total)
  redis.call('SET', key, totals[i], 'EX', step.e)
end
return {counts, totals}
"""
)

# KEYS: the shared slot's claim, its block times, and with a profile its own block times.
# ARGV: window in seconds, token, the claim's life in milliseconds. Whether the claim was taken,
# and the blocks counted.
_CLAIM = (
    _NOW
    + """
local taken = redis.call('SET', KEYS[1], ARGV[2], 'NX', 'PX', ARGV[3])
local horizon, count = num(now - tonumber(ARGV[1])), 0
for i = 2, #KEYS do
  redis.call('ZREMRANGEBYSCORE', KEYS[i], '-inf', horizon)
  count = count + redis.call('ZCARD', KEYS[i])
end
return {taken and 1 or 0, count}
"""
)

# KEYS: the shared slot's block times, and with a profile its own. ARGV: window in seconds.
_REPEAT_COUNT = (
    _NOW
    + """
local horizon, count = num(now - tonumber(ARGV[1])), 0
for i = 1, #KEYS do
  redis.call('ZREMRANGEBYSCORE', KEYS[i], '-inf', horizon)
  count = count + redis.call('ZCARD', KEYS[i])
end
return count
"""
)

# KEYS: the slot's block times, the tenant's index of slots. ARGV: window in seconds, a new
# member's name, the most times kept, the most slots a tenant may hold.
_REPEAT_NOTE = (
    _NOW
    + """
local window = tonumber(ARGV[1])
local horizon, keep = num(now - window), math.ceil(window * 1000)
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', horizon)
redis.call('ZADD', KEYS[1], num(now), ARGV[2])
redis.call('ZREMRANGEBYRANK', KEYS[1], 0, -tonumber(ARGV[3]) - 1)
redis.call('PEXPIRE', KEYS[1], keep)
redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', horizon)
redis.call('ZADD', KEYS[2], num(now), KEYS[1])
while redis.call('ZCARD', KEYS[2]) > tonumber(ARGV[4]) do
  local oldest = redis.call('ZPOPMIN', KEYS[2])
  redis.call('DEL', oldest[1])
end
redis.call('PEXPIRE', KEYS[2], keep)
return 1
"""
)

# KEYS: claim. ARGV: token.
_UNCLAIM = """
if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end
return 0
"""

# KEYS: the tenant and guard point's escalation times, the tenant's alert mark.
# ARGV: window in seconds, cap, a new member's name. 1 allowed, 2 the first refusal, 0 refused.
_REFUSAL = (
    _NOW
    + """
local window = tonumber(ARGV[1])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', num(now - window))
if redis.call('ZCARD', KEYS[1]) < tonumber(ARGV[2]) then
  redis.call('ZADD', KEYS[1], num(now), ARGV[3])
  redis.call('PEXPIRE', KEYS[1], math.ceil(window * 1000))
  return 1
end
if redis.call('SET', KEYS[2], '1', 'NX', 'PX', math.ceil(window * 1000)) then return 2 end
return 0
"""
)

# KEYS: breaker, hold.
_HEALTH_READ = (
    _NOW
    + """
local open = redis.call('HMGET', KEYS[1], 'cause', 'delay', 'next_at')
local hold = redis.call('HMGET', KEYS[2], 'held', 'version')
local wait = false
if open[3] then wait = num(math.max(0, tonumber(open[3]) - now)) end
return {open[1], open[2], wait, hold[1], hold[2]}
"""
)

# KEYS: breaker. ARGV: operation, delay, probe in (seconds), cause, seconds to keep it.
_BREAKER = (
    _NOW
    + """
local op, delay = ARGV[1], ARGV[2]
local next_at = redis.call('HGET', KEYS[1], 'next_at')
if op == 'trip' then
  if next_at then return 0 end
  redis.call('HSET', KEYS[1], 'cause', ARGV[4], 'delay', delay,
             'next_at', num(now + tonumber(ARGV[3])))
else
  if not next_at then return -1 end
  if op == 'claim' and now < tonumber(next_at) then return 0 end
  redis.call('HSET', KEYS[1], 'delay', delay, 'next_at', num(now + tonumber(ARGV[3])))
end
redis.call('EXPIRE', KEYS[1], ARGV[5])
return 1
"""
)


# One run as the store has it (M6-04). KEYS: the record's epoch, the run. ARGV: an id for a new
# epoch. **The epoch is the server's own run id**: a restart, or a failover to another server,
# may have lost writes, and starts a new record.
_RUN_SNAPSHOT = (
    _NOW
    + """
local server = string.match(redis.call('INFO', 'server'), 'run_id:(%x+)')
local held = redis.call('HMGET', KEYS[1], 'server', 'id', 'since')
if held[1] ~= server or not held[2] or not held[3] then
  held = {server, ARGV[1], num(now)}
  redis.call('HSET', KEYS[1], 'server', server, 'id', ARGV[1], 'since', held[3])
end
local run = redis.call('HMGET', KEYS[2], 'v', 's')
return {num(now), held[3], held[2], run[2] or false, tonumber(run[1] or 0)}
"""
)

# Replace a run if neither it nor the epoch has changed. KEYS: the epoch, the run, the tenant's
# runs by when they end, then one key per escalation item. ARGV: the epoch read, the version
# read, the state, when the run ends (milliseconds), the most runs a tenant may have, the run's
# id. 1 written, 0 changed since it was read, -1 the tenant has as many runs as it may.
_RUN_COMMIT = (
    _NOW
    + """
local server = string.match(redis.call('INFO', 'server'), 'run_id:(%x+)')
local held = redis.call('HMGET', KEYS[1], 'server', 'id')
if held[1] ~= server or held[2] ~= ARGV[1] then return 0 end
local version = tonumber(redis.call('HGET', KEYS[2], 'v') or 0)
if version ~= tonumber(ARGV[2]) then return 0 end
if version == 0 then
  redis.call('ZREMRANGEBYSCORE', KEYS[3], '-inf', math.floor(now * 1000))
  if redis.call('ZCARD', KEYS[3]) >= tonumber(ARGV[5]) then return -1 end
end
redis.call('HSET', KEYS[2], 'v', version + 1, 's', ARGV[3])
redis.call('PEXPIREAT', KEYS[2], ARGV[4])
redis.call('ZADD', KEYS[3], ARGV[4], ARGV[6])
local last = redis.call('ZRANGE', KEYS[3], -1, -1, 'WITHSCORES')
redis.call('PEXPIREAT', KEYS[3], last[2])
for i = 4, #KEYS do redis.call('SET', KEYS[i], ARGV[6], 'PXAT', ARGV[4]) end
return 1
"""
)


def _tag(tenant_id: str) -> str:
    return "{" + tenant_id + "}"


def _name(namespace: str, kind: str, *parts: str) -> str:
    return ":".join((namespace, kind, *parts))


def _take_call(namespace: str, take: RateTake) -> tuple[list[str], list[str]]:
    """:data:`_TAKE`'s keys and argument."""
    keys = [_name(namespace, limit.kind, limit.key, limit.period) for limit in take.limits]
    keys += [_name(namespace, "bucket", draw.key) for draw in take.draws]
    keys += [_name(namespace, "spend", spend.key, spend.period) for spend in take.spends]
    step = {
        "l": [limit.limit for limit in take.limits],
        "d": [[draw.amount, draw.rate_per_s, draw.capacity] for draw in take.draws],
        "s": [spend.usd for spend in take.spends],
        "i": IDLE_MARGIN_MS,
        "e": SPEND_TTL_S,
    }
    return keys, [json.dumps(step)]


def _taken(reply: list[Any]) -> RateTaken:
    outcome, index, wait, values, totals = reply
    return RateTaken(
        over=int(index) if outcome == "over" else None,
        short=int(index) if outcome == "short" else None,
        wait_s=float(wait),
        values=tuple(float(v) for v in values),
        totals=tuple(float(v) for v in totals),
    )


def _post_call(namespace: str, post: RatePost) -> tuple[list[str], list[str]]:
    """:data:`_POST`'s keys and argument."""
    keys = [_name(namespace, "requests", key, period) for key, period in post.counts]
    keys += [_name(namespace, "bucket", move.key) for move in post.adjusts]
    keys += [_name(namespace, "spend", spend.key, spend.period) for spend in post.spends]
    step = {
        "c": len(post.counts),
        "a": [[move.amount, move.rate_per_s, move.capacity] for move in post.adjusts],
        "s": [spend.usd for spend in post.spends],
        "i": IDLE_MARGIN_MS,
        "r": REQUESTS_TTL_S,
        "e": SPEND_TTL_S,
    }
    return keys, [json.dumps(step)]


def _posted(reply: list[Any]) -> RatePosted:
    counts, totals = reply
    return RatePosted(tuple(int(c) for c in counts), tuple(float(v) for v in totals))


def _bucket_args(op: str, amount: float, rate_per_s: float, capacity: float) -> list[Any]:
    return [op, repr(float(amount)), repr(rate_per_s), repr(capacity), IDLE_MARGIN_MS]


class RedisRateStore:
    """The :class:`~guardrail_engine.gateway.token_rate.TokenRateStore`. Synchronous, as that
    port is. ``now`` is ignored: the server keeps the time."""

    def __init__(self, client: redis.Redis, namespace: str) -> None:
        self._client = client
        self._namespace = namespace
        self._bucket = client.register_script(_BUCKET)
        self._count = client.register_script(_COUNT)
        self._spend = client.register_script(_SPEND)
        self._take = client.register_script(_TAKE)
        self._post = client.register_script(_POST)

    def __repr__(self) -> str:
        return "RedisRateStore()"

    def take(self, take: RateTake, *, now: float) -> RateTaken:
        keys, args = _take_call(self._namespace, take)
        return _taken(self._take(keys=keys, args=args))

    def post(self, post: RatePost, *, now: float) -> RatePosted:
        keys, args = _post_call(self._namespace, post)
        return _posted(self._post(keys=keys, args=args))

    def _key(self, kind: str, *parts: str) -> str:
        return ":".join((self._namespace, kind, *parts))

    def _run_bucket(
        self, op: str, project_id: str, amount: float, rate_per_s: float, capacity: float
    ) -> float:
        return float(
            self._bucket(
                keys=[self._key("bucket", project_id)],
                args=_bucket_args(op, amount, rate_per_s, capacity),
            )
        )

    def acquire(
        self, project_id: str, tokens: float, *, now: float, rate_per_s: float, capacity: float
    ) -> float:
        return self._run_bucket("acquire", project_id, tokens, rate_per_s, capacity)

    def level(self, project_id: str, *, now: float, rate_per_s: float, capacity: float) -> float:
        return self._run_bucket("level", project_id, 0, rate_per_s, capacity)

    def adjust(
        self, project_id: str, delta: float, *, now: float, rate_per_s: float, capacity: float
    ) -> None:
        self._run_bucket("adjust", project_id, delta, rate_per_s, capacity)

    def count_request(self, project_id: str, period: str) -> int:
        key = self._key("requests", project_id, period)
        return int(self._count(keys=[key], args=[REQUESTS_TTL_S]))

    def requests(self, project_id: str, period: str) -> int:
        return int(self._client.get(self._key("requests", project_id, period)) or 0)

    def add_spend(self, project_id: str, period: str, usd: float) -> float:
        key = self._key("spend", project_id, period)
        return float(self._spend(keys=[key], args=[repr(float(usd)), SPEND_TTL_S]))

    def spend(self, project_id: str, period: str) -> float:
        return float(self._client.get(self._key("spend", project_id, period)) or 0.0)


class RedisAwaitedRateSteps:
    """The same operations on a check's path, awaited
    (:class:`~guardrail_engine.shared.rate.AwaitableRateSteps`)."""

    def __init__(self, client: redis.asyncio.Redis, namespace: str) -> None:
        self._namespace = namespace
        self._take = client.register_script(_TAKE)
        self._post = client.register_script(_POST)
        self._bucket = client.register_script(_BUCKET)

    def __repr__(self) -> str:
        return "RedisAwaitedRateSteps()"

    async def take_async(self, take: RateTake, *, now: float) -> RateTaken:
        keys, args = _take_call(self._namespace, take)
        return _taken(await self._take(keys=keys, args=args))

    async def post_async(self, post: RatePost, *, now: float) -> RatePosted:
        keys, args = _post_call(self._namespace, post)
        return _posted(await self._post(keys=keys, args=args))

    async def level_async(
        self, project_id: str, *, now: float, rate_per_s: float, capacity: float
    ) -> float:
        return float(
            await self._bucket(
                keys=[_name(self._namespace, "bucket", project_id)],
                args=_bucket_args("level", 0, rate_per_s, capacity),
            )
        )


class RedisSharedHealth:
    """The :class:`~guardrail_engine.gateway.shared_health.SharedHealth`. Synchronous."""

    def __init__(self, client: redis.Redis, namespace: str) -> None:
        self._client = client
        self._namespace = namespace
        self._read = client.register_script(_HEALTH_READ)
        self._breaker = client.register_script(_BREAKER)

    def __repr__(self) -> str:
        return "RedisSharedHealth()"

    def _key(self, scope: str) -> str:
        return f"{self._namespace}:breaker:{scope}"

    def read(self, scope: str) -> SharedView:
        cause, delay, wait, held, version = self._read(
            keys=[self._key(scope), f"{self._namespace}:hold"]
        )
        breaker = None if wait is None else SharedBreaker(cause, float(delay), float(wait))
        hold = None if version is None else SharedHold(held == "1", version)
        return SharedView(breaker, hold)

    def _change(
        self, scope: str, op: str, delay_s: float, probe_in_s: float, cause: str = ""
    ) -> int:
        return int(
            self._breaker(
                keys=[self._key(scope)],
                args=[op, repr(float(delay_s)), repr(float(probe_in_s)), cause, HEALTH_TTL_S],
            )
        )

    def trip(self, scope: str, cause: str, delay_s: float) -> None:
        self._change(scope, "trip", delay_s, delay_s, cause)

    def claim_probe(self, scope: str, delay_s: float) -> str:
        answer = self._change(scope, "claim", delay_s, delay_s)
        return {1: PROBE_CLAIMED, 0: PROBE_NOT_DUE}.get(answer, PROBE_NOT_OPEN)

    def schedule_probe(self, scope: str, delay_s: float, probe_in_s: float) -> None:
        self._change(scope, "schedule", delay_s, probe_in_s)

    def close(self, scope: str) -> None:
        self._client.delete(self._key(scope))

    def set_hold(self, held: bool) -> str:
        version = uuid.uuid4().hex
        self._client.hset(
            f"{self._namespace}:hold",
            mapping={"held": "1" if held else "0", "version": version},
        )
        return version


class RedisRepeatAttempts:
    """The shared store's repeat counts and claims
    (:class:`~guardrail_engine.shared.stores.RepeatBackend`). One tenant may have at most
    ``config.max_keys_per_tenant`` contents counted; there is no bound over all tenants but the
    window's expiry."""

    def __init__(
        self, client: redis.asyncio.Redis, namespace: str, config: RepeatConfig | None = None
    ) -> None:
        self._client = client
        self._namespace = namespace
        self._config = config or RepeatConfig()
        self._count = client.register_script(_REPEAT_COUNT)
        self._note = client.register_script(_REPEAT_NOTE)
        self._release = client.register_script(_UNCLAIM)
        self._claim = client.register_script(_CLAIM)

    def __repr__(self) -> str:
        return "RedisRepeatAttempts()"

    def _key(self, kind: str, slot: RepeatSlot) -> str:
        named = [slot.guard_point, slot.tool, slot.key, slot.bundle_hash]
        if slot.profile is not None:  # a shared slot's name is as it was
            named.append(slot.profile)
        ident = json.dumps(named)
        digest = hashlib.sha256(ident.encode("utf-8", "surrogatepass")).hexdigest()
        return f"{self._namespace}:{kind}:{_tag(slot.tenant_id)}:{digest}"

    def _blocks(self, slot: RepeatSlot) -> list[str]:
        """The keys whose blocks count against ``slot``."""
        keys = [self._key("blocks", slot.shared)]
        return keys if slot.profile is None else [*keys, self._key("blocks", slot)]

    async def blocked(self, slot: RepeatSlot) -> int:
        return int(await self._count(keys=self._blocks(slot), args=[repr(self._config.window_s)]))

    async def note_block(self, slot: RepeatSlot) -> None:
        index = f"{self._namespace}:blocks:{_tag(slot.tenant_id)}"
        await self._note(
            keys=[self._key("blocks", slot), index],
            args=[
                repr(self._config.window_s),
                secrets.token_hex(8),
                max(MAX_BLOCK_TIMES, self._config.threshold),
                self._config.max_keys_per_tenant,
            ],
        )

    async def claim(self, slot: RepeatSlot, ttl_s: float) -> tuple[str | None, int]:
        token = secrets.token_hex(16)
        taken, count = await self._claim(
            keys=[self._key("claim", slot.shared), *self._blocks(slot)],
            args=[repr(self._config.window_s), token, max(1, int(ttl_s * 1000))],
        )
        return (token if taken else None), int(count)

    async def unclaim(self, slot: RepeatSlot, token: str) -> None:
        await self._release(keys=[self._key("claim", slot.shared)], args=[token])


class RedisRunStates:
    """The shared store's side of the run state (M6-04,
    :class:`~guardrail_engine.shared.stores.RunStateBackend`). Each run is one key holding its
    state as text and a version. **The judging isn't here:** amounts are exact decimals, which
    a script's numbers can't hold, so a script only reads, and writes if nothing has changed."""

    def __init__(self, client: redis.asyncio.Redis, namespace: str) -> None:
        self._client = client
        self._namespace = namespace
        self._snapshot = client.register_script(_RUN_SNAPSHOT)
        self._commit = client.register_script(_RUN_COMMIT)

    def __repr__(self) -> str:
        return "RedisRunStates()"

    def _epoch_key(self) -> str:
        return f"{self._namespace}:runs:epoch"

    def _run_key(self, tenant_id: str, run_id: str) -> str:
        return f"{self._namespace}:run:{_tag(tenant_id)}:{run_id}"

    def _item_key(self, tenant_id: str, item_id: str) -> str:
        return f"{self._namespace}:run-item:{_tag(tenant_id)}:{item_id}"

    async def snapshot(self, tenant_id: str, run_id: str) -> Snapshot:
        now, since, epoch, state, version = await self._snapshot(
            keys=[self._epoch_key(), self._run_key(tenant_id, run_id)],
            args=[uuid.uuid4().hex],
        )
        return Snapshot(float(now), float(since), str(epoch), state, int(version))

    async def commit(
        self,
        tenant_id: str,
        run_id: str,
        seen: Snapshot,
        state: str,
        *,
        expires_at: float,
        max_runs: int,
        items: Sequence[str] = (),
    ) -> int:
        """1 written, 0 changed since it was read, -1 the tenant is full."""
        keys = [
            self._epoch_key(),
            self._run_key(tenant_id, run_id),
            # the tenant's runs, and apart from them its end users' states (M6-04 step 5)
            f"{self._namespace}:{'users' if run_id.startswith('u:') else 'runs'}:{_tag(tenant_id)}",
            *(self._item_key(tenant_id, item) for item in items),
        ]
        args = [seen.epoch, seen.version, state, int(expires_at * 1000), max_runs, run_id]
        return int(await self._commit(keys=keys, args=args))

    async def run_of_item(self, tenant_id: str, item_id: str) -> str | None:
        return await self._client.get(self._item_key(tenant_id, item_id))


class RedisRefusalCap:
    """The shared store's refusal-escalation cap
    (:class:`~guardrail_engine.shared.stores.RefusalBackend`)."""

    def __init__(
        self, client: redis.asyncio.Redis, namespace: str, config: RefusalConfig | None = None
    ) -> None:
        self._namespace = namespace
        self._config = config or RefusalConfig()
        self._take = client.register_script(_REFUSAL)

    def __repr__(self) -> str:
        return "RedisRefusalCap()"

    async def take(self, tenant_id: str, guard_point: str) -> Take:
        base = f"{self._namespace}:escalations:{_tag(tenant_id)}"
        answer = int(
            await self._take(
                # the second name is no guard point's, whatever they come to be called
                keys=[f"{base}:{guard_point}", f"{base}-alerted"],
                args=[repr(self._config.window_s), self._config.cap, secrets.token_hex(8)],
            )
        )
        return Take(answer == 1, first_denial=answer == 2)


class RedisStoreURLError(ValueError):
    """The store's URL can't be used. The message never holds the URL, which has a password."""


LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
URL_OPTIONS = frozenset({"db"})
"""What the URL's query may set. The client library lets any option there replace the one given
in code: certificate checks, timeouts and retries among them."""


def check_url(url: str, *, require_tls: bool) -> None:
    """``redis://``, ``rediss://`` or ``unix://``, with no option but those of
    :data:`URL_OPTIONS`. With ``require_tls``, plain ``redis://`` is taken only for this
    machine."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
        _ = parts.port
    except ValueError:
        raise RedisStoreURLError("the shared store's URL can't be read") from None
    if parts.scheme not in ("redis", "rediss", "unix"):
        raise RedisStoreURLError("the shared store's URL must be redis://, rediss:// or unix://")
    if parts.scheme != "unix" and not host:
        raise RedisStoreURLError("the shared store's URL names no host")
    if require_tls and parts.scheme == "redis" and host not in LOOPBACK_HOSTS:
        raise RedisStoreURLError(
            "the shared store needs TLS here (rediss://): plain redis:// only to this machine"
        )
    # read the way the client library reads it, so that an encoded name is the name
    if set(parse_qs(parts.query, keep_blank_values=True)) - URL_OPTIONS:
        raise RedisStoreURLError(
            "the only option the shared store's URL may set is db: the others could weaken "
            "certificate checks, or change a timeout or retry"
        )


class RedisClients:
    """The two clients of one store: the synchronous one the rate store and the provider
    health use, and the asynchronous one the rest uses. Each timeout bounds its client's
    connections and replies."""

    def __init__(
        self, url: str, *, timeout_s: float, async_timeout_s: float, max_connections: int = 64
    ) -> None:
        def bounded(seconds: float) -> dict[str, float]:
            return {"socket_timeout": seconds, "socket_connect_timeout": seconds}

        options: dict[str, Any] = {
            "decode_responses": True,
            "protocol": 2,
            "retry_on_error": [],
        }
        try:
            self.sync = redis.Redis.from_url(
                url,
                retry=Retry(NoBackoff(), 0),
                max_connections=max_connections,
                **bounded(timeout_s),
                **options,
            )
            # A call waits for a free connection (within its timeout). The default pool
            # refuses one more, which would read as a store that failed.
            pool = redis.asyncio.BlockingConnectionPool.from_url(
                url,
                retry=AsyncRetry(NoBackoff(), 0),
                max_connections=max_connections,
                timeout=async_timeout_s,
                **bounded(async_timeout_s),
                **options,
            )
            self.asynchronous = redis.asyncio.Redis.from_pool(pool)
        except (ValueError, redis.RedisError):
            raise RedisStoreURLError("the shared store's URL can't be used") from None

    def __repr__(self) -> str:
        return "RedisClients()"

    def probe(self, namespace: str) -> None:
        """A write, so that a server that only reads (a replica, or one out of memory) fails
        it."""
        self.sync.set(f"{namespace}:probe", "1", px=1000)

    async def aclose(self) -> None:
        try:
            await self.asynchronous.aclose()
        finally:
            self.sync.close()


def backend(
    url: str,
    *,
    namespace: str,
    timeout_s: float,
    async_timeout_s: float,
    repeat: RepeatConfig,
    refusal: RefusalConfig,
) -> SharedBackend:
    """The shared store at ``url``. Nothing is connected yet."""
    clients = RedisClients(url, timeout_s=timeout_s, async_timeout_s=async_timeout_s)
    return SharedBackend(
        rate=RedisRateStore(clients.sync, namespace),
        health=RedisSharedHealth(clients.sync, namespace),
        repeats=RedisRepeatAttempts(clients.asynchronous, namespace, repeat),
        refusals=RedisRefusalCap(clients.asynchronous, namespace, refusal),
        runs=RedisRunStates(clients.asynchronous, namespace),
        probe=lambda: clients.probe(namespace),
        aclose=clients.aclose,
        awaited_rate=RedisAwaitedRateSteps(clients.asynchronous, namespace),
    )


__all__ = [
    "RedisAwaitedRateSteps",
    "RedisClients",
    "RedisRateStore",
    "RedisRefusalCap",
    "RedisRepeatAttempts",
    "RedisSharedHealth",
    "RedisStoreURLError",
    "backend",
    "check_url",
]
