import sqlite3
from contextlib import closing
from dataclasses import replace

from pdftrans.config.models import ProviderProfile
from pdftrans.storage.cache import TwoTierCache, cache_key
from pdftrans.translators.registry import ADAPTERS
from pdftrans.translators.types import TranslateRequest


def test_key_matches_effective_request():
    req = TranslateRequest("hello", "en", "zh-CN")
    profile = ProviderProfile(preset="deepseek", api_key_env="KEY")

    def key(p=profile, r=req):
        return cache_key(p, r, ADAPTERS[p.provider].prepare(p, r))

    assert len(key()) == 32
    assert key() == key(profile.model_copy(update={"api_key_env": "OTHER", "qps": 20}))
    for field, value in (("model", "x"), ("model_revision", "r2"), ("endpoint", "http://local")):
        assert key() != key(profile.model_copy(update={field: value}))
    for field, value in (
        ("lang_in", "fr"),
        ("lang_out", "de"),
        ("text", "world"),
        ("path", "llm"),
        ("glossary_digest", "other"),
    ):
        assert key() != key(r=replace(req, **{field: value}))
    thinking = ProviderProfile(preset="deepseek", options={"thinking_mode": "enabled"})
    assert key() != key(thinking)
    json_profile = ProviderProfile(preset="deepseek", options={"json_mode": True})
    assert key() == key(json_profile)
    assert key() != key(json_profile, replace(req, rate_limit_params={"request_json_mode": True}))


def test_late_put_and_hit_flush_after_clear(tmp_path):
    a, b = (TwoTierCache(tmp_path / "shared.db") for _ in range(2))
    key = bytes(range(32))
    try:
        epoch, miss = a.lookup(key)
        assert miss is None
        assert a.put(key, "old", epoch)
        assert a.lookup(key) == (epoch, "old")
        assert b.clear() == epoch + 1
        assert b.put(key, "new", epoch + 1)
        a.flush_hits()
        assert b.stats()["hits"] == 0
        assert not a.put(key, "stale", epoch)
        assert a.lookup(key) == (epoch + 1, "new")
        a.flush_hits()
        assert b.stats()["hits"] == 1
        assert a._db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    finally:
        a.close()
        b.close()


def test_only_memory_hits_need_a_version_probe(tmp_path):
    path = tmp_path / "shared.db"
    key, other = bytes(32), bytes(range(32))
    with closing(TwoTierCache(path)) as reader, closing(TwoTierCache(path)) as writer:
        assert reader.put(key, "first", 0)
        assert writer.put(key, "second", 0)
        queries = []
        reader._db.set_trace_callback(queries.append)
        assert reader.lookup(other) == (0, None)
        assert len(queries) == 1 and queries[0].startswith("SELECT")
        assert reader.lookup(key) == (0, "second")
        assert queries.count("PRAGMA data_version") == 1


def test_other_connection_can_replace_or_evict_without_clearing(tmp_path):
    path = tmp_path / "shared.db"
    key, other, large = (bytes([i]) * 32 for i in range(3))
    with closing(TwoTierCache(path, 100)) as reader, closing(TwoTierCache(path, 100)) as writer:
        assert reader.put(key, "old", 0)
        assert reader.put(other, "keep", 0)
        assert reader.lookup(key) == (0, "old")
        assert reader.lookup(other) == (0, "keep")
        assert writer.put(key, "new", 0)
        assert reader.lookup(key) == (0, "new")
        # Preserve pending hits on unchanged entries only.
        reader.flush_hits()
        counts = dict(writer._db.execute("SELECT key,hits FROM translations"))
        assert counts == {key: 1, other: 1}
        assert writer.put(large, "x" * 60, 0)
        assert reader.lookup(key) == reader.lookup(other) == (0, None)
        assert reader.lookup(large) == (0, "x" * 60)


def test_pending_hit_does_not_transfer_to_local_replacement(tmp_path):
    with closing(TwoTierCache(tmp_path / "shared.db")) as cache:
        key = bytes(32)
        assert cache.put(key, "old", 0)
        assert cache.lookup(key) == (0, "old")
        assert cache.put(key, "new", 0)
        assert cache.stats()["hits"] == 0


def test_stats_write_failure_does_not_turn_a_hit_into_a_miss(tmp_path, monkeypatch):
    def unavailable():
        raise sqlite3.OperationalError("read only")

    with closing(TwoTierCache(tmp_path / "shared.db")) as cache:
        key = bytes(32)
        assert cache.put(key, "valid", 0)
        with monkeypatch.context() as patch:
            patch.setattr(cache, "flush_hits", unavailable)
            for _ in range(128):
                assert cache.lookup(key) == (0, "valid")
                assert cache._hits.total() < 64


def test_eviction_keeps_just_committed_translation_after_clock_change(tmp_path, monkeypatch):
    with closing(TwoTierCache(tmp_path / "shared.db", target_bytes=65)) as cache:
        old, new = bytes(32), bytes([1]) * 32
        assert cache.put(old, "old", 0)
        monkeypatch.setattr("pdftrans.storage.cache.time.time_ns", lambda: 1)
        assert cache.put(new, "new", 0)
        assert cache.lookup(new) == (0, "new")
        assert cache.lookup(old) == (0, None)


def test_budget_eviction_and_disk_limits(tmp_path):
    store = TwoTierCache(tmp_path / "translations.db", target_bytes=160, l1_size=2, item_limit=70)
    try:
        assert not store.put(bytes(32), "x" * 80, 0)
        assert not store.put(bytes(32), "", 0)
        for i in range(10):
            store.put(bytes([i]) * 32, "x" * 12, 0)
        assert len(store._lru) == 2
        assert store.lookup(bytes(32))[1] is None
        assert store.stats()["bytes"] <= 160
        store.min_free = 1 << 60
        assert not store.put(bytes(32), "no disk", 0)
        store.min_free = 0
        store.maintain(vacuum=True)
        assert store.stats()["entries"] == 3
    finally:
        store.close()
