"""Notícias (RSS + GDELT): parsing seguro, classificação, deduplicação, isolamento de fontes e consultas."""
import json
import urllib.error
from datetime import datetime, timedelta, timezone

import pytest
from prumo_engine import news

NOW = datetime.now(timezone.utc)


def rfc(dt):
    return dt.strftime("%a, %d %b %Y %H:%M:%S +0000")


def rss(*entries):
    body = "".join(f"<item><title>{t}</title><link>{u}</link><pubDate>{rfc(d)}</pubDate></item>" for t, u, d in entries)
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>{body}</channel></rss>'.encode()


def src(sid="s1", kind="rss", url="https://feeds.example.com/rss.xml", **kw):
    return {"id": sid, "name": sid.upper(), "kind": kind, "url": url, "region": "Global", **kw}


class Resp:
    def __init__(self, data, url):
        self._d, self._u = data, url
        self.headers = {"Content-Type": "application/xml"}

    def read(self, n=-1):
        return self._d[: n if n and n > 0 else None]

    def geturl(self):
        return self._u

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


# ------------------------------------------------------------------ parsing
def test_parse_rss_and_atom():
    items = news.parse_feed(rss(("Fed <b>cuts</b> rates &amp; markets rally", "https://a.com/1", NOW)))
    assert items[0]["title"] == "Fed cuts rates & markets rally"
    assert items[0]["published"].tzinfo is not None
    atom = b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Oil jumps</title><link rel="alternate" href="https://a.com/2"/><updated>2026-12-01T10:00:00Z</updated></entry></feed>'
    parsed = news.parse_feed(atom)
    assert parsed[0]["url"] == "https://a.com/2" and parsed[0]["published"].hour == 10


def test_parse_rejects_entity_expansion_and_unsafe_links():
    bomb = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]><rss><channel><item><title>&b;</title><link>https://a.com</link></item></channel></rss>'
    with pytest.raises(ValueError, match="DOCTYPE"):
        news.parse_feed(bomb)
    with pytest.raises(ValueError, match="XML inválido"):
        news.parse_feed(b"<rss><channel>")
    bad = b'<rss><channel><item><title>x</title><link>javascript:alert(1)</link></item><item><title>y</title><link>https://user:pw@a.com/</link></item></channel></rss>'
    assert news.parse_feed(bad) == []


def test_parse_gdelt():
    payload = {"articles": [{"url": "https://site.com/a", "title": "Oil prices surge on OPEC cut", "seendate": "20261201T153000Z", "domain": "site.com"},
                            {"url": "ftp://x", "title": "ignorado", "seendate": "20261201T153000Z"}]}
    items = news.parse_gdelt(json.dumps(payload).encode())
    assert len(items) == 1 and items[0]["published"].hour == 15 and items[0]["domain"] == "site.com"
    with pytest.raises(ValueError, match="não é JSON"):
        news.parse_gdelt(b"<html>rate limited</html>")


# ------------------------------------------------------------------ classificação
def test_classification_whole_words_and_scores():
    assert news.classify_news("Reunião Federal sobre serviços") [1] == 0                  # "Federal" não é "Fed"
    tags, rel, impact = news.classify_news("Fed holds interest rates as inflation cools")
    assert {"BANCOS_CENTRAIS", "INFLACAO"} <= set(tags) and rel == 100 and impact == "ALTA"
    assert news.classify_news("Brazil central bank signals Selic path")[2] == "ALTA"
    assert news.classify_news("Oil climbs as OPEC weighs output")[2] == "MEDIA"
    assert news.classify_news("Celebrity wedding photos released")[2] == "RUIDO"
    assert "BRASIL" in news.classify_news("Ibovespa fecha em alta com dólar em queda")[0]


# ------------------------------------------------------------------ ingestão
def test_ingest_filters_dedupes_and_clamps(tmp_path, monkeypatch):
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path))
    items = [
        {"title": "Fed raises interest rates", "url": "https://a.com/1", "published": NOW - timedelta(minutes=5)},
        {"title": "FED raises interest rates!", "url": "https://b.com/9", "published": NOW},                   # mesmo título (outra fonte)
        {"title": "Oil plunges after OPEC", "url": "https://a.com/2", "published": NOW + timedelta(hours=5)},   # futuro: limitado a agora
        {"title": "Fed meeting from last week", "url": "https://a.com/3", "published": NOW - timedelta(hours=100)},  # velho
        {"title": "Cat video goes viral", "url": "https://a.com/4", "published": NOW},                          # sem relevância
    ]
    assert news.ingest(items, src(), NOW) == 2
    out = news.list_news()
    assert out["count"] == 2
    assert all(datetime.fromisoformat(i["published_at"]) <= NOW + timedelta(seconds=1) for i in out["items"])
    assert news.ingest(items, src(), NOW) == 0                                                                  # idempotente


def test_listing_filters_and_order(tmp_path, monkeypatch):
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path))
    news.ingest([{"title": "Fed signals rate cut as inflation eases", "url": "https://a.com/2", "published": NOW - timedelta(hours=2)}], src(), NOW - timedelta(hours=2))  # 100
    news.ingest([{"title": "Oil rises as OPEC trims output", "url": "https://a.com/3", "published": NOW - timedelta(hours=1)}], src(), NOW - timedelta(hours=1))  # 30
    news.ingest([{"title": "Stocks edge higher on Wall Street", "url": "https://a.com/1", "published": NOW}], src(), NOW)  # 15
    assert [i["relevance"] for i in news.list_news()["items"]] == [15, 30, 100]          # chegada mais recente primeiro (available_at)
    assert [i["relevance"] for i in news.list_news(sort="impact")["items"]] == [100, 30, 15]
    assert news.list_news(min_relevance=60)["count"] == 1
    assert news.list_news(category="commodities")["count"] == 1
    assert news.list_news(since=(NOW - timedelta(minutes=90)).isoformat())["count"] == 2
    assert news.list_news(as_of=(NOW - timedelta(minutes=30)).isoformat())["count"] == 2
    with pytest.raises(ValueError):
        news.list_news(since="2026-12-01")                                              # sem fuso: recusado


# ------------------------------------------------------------------ rede / isolamento
def test_refresh_isolates_failing_sources_and_reports_status(tmp_path, monkeypatch):
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path))
    good = rss(("Fed hikes interest rates unexpectedly", "https://good.example.com/a", NOW))

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        if "good" in url:
            return Resp(good, url)
        if "down" in url:
            raise urllib.error.URLError("conexão recusada")
        if "evil" in url:
            return Resp(good, "https://attacker.net/x")                                 # redirecionou para fora
        return Resp(b"<html>nao e feed</html>", url)

    monkeypatch.setattr(news.urllib.request, "urlopen", fake_urlopen)
    sources = {"rss": [src("good", url="https://feeds.good.example.com/r.xml"), src("down", url="https://feeds.down.example.com/r.xml"),
                       src("evil", url="https://feeds.evil.example.com/r.xml"), src("junk", url="https://feeds.junk.example.com/r.xml")], "gdelt": []}
    result = news.refresh_news(sources, force=True)
    by_id = {r["id"]: r for r in result["sources"]}
    assert by_id["good"]["ok"] and by_id["good"]["new"] == 1
    assert not by_id["down"]["ok"] and not by_id["evil"]["ok"] and not by_id["junk"]["ok"]
    assert "não permitido" in by_id["evil"]["error"]
    status = news.news_status()
    assert status["sources_ok"] == 1 and status["sources_total"] == 4 and status["stale"] is False
    assert {s["id"]: s["status"] for s in status["sources"]}["down"] == "error"
    again = news.refresh_news(sources)                                                   # sem force: respeita o intervalo mínimo
    assert again["attempted"] == 0 and again["skipped_recent"] == 4


def test_gdelt_refresh_builds_safe_query_and_respects_spacing(tmp_path, monkeypatch):
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path))
    seen = {}

    def fake_urlopen(request, timeout=None):
        seen["url"] = request.full_url
        body = json.dumps({"articles": [{"url": "https://x.com/1", "title": "Brazil cuts Selic rate", "seendate": NOW.strftime("%Y%m%dT%H%M%SZ"), "domain": "x.com"}]})
        return Resp(body.encode(), request.full_url)

    monkeypatch.setattr(news.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(news, "GDELT_SPACING_S", 0.0)
    gd = {"id": "gdelt_t", "name": "GDELT T", "kind": "gdelt", "query": '(Brazil OR "central bank")', "timespan": "2h", "maxrecords": 999, "region": "Global"}
    result = news.refresh_news({"rss": [], "gdelt": [gd]}, force=True)
    assert result["new_items"] == 1 and "api.gdeltproject.org" in seen["url"] and "maxrecords=250" in seen["url"]
    assert news.list_news()["items"][0]["source"] == "x.com"


def test_status_is_stale_without_success_and_prune_caps_rows(tmp_path, monkeypatch):
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path))
    assert news.news_status()["stale"] is True and "DESATUALIZADAS" in news.news_status()["warning"]
    monkeypatch.setattr(news, "MAX_ROWS", 3)
    news.ingest([{"title": f"Fed rate decision number {i} interest rates", "url": f"https://a.com/{i}", "published": NOW - timedelta(minutes=i)} for i in range(6)], src(), NOW)
    news.prune(NOW)
    assert news.list_news()["count"] == 3


# ------------------------------------------------------------------ configuração
def test_shipped_sources_are_valid_and_user_override_wins(tmp_path, monkeypatch):
    from pathlib import Path
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path))
    config = Path(news.__file__).resolve().parents[2] / "config"
    loaded = news.load_sources(config)
    assert len(loaded["rss"]) >= 10 and loaded["gdelt"] and all(s["url"].startswith("https://") for s in loaded["rss"])
    (tmp_path / "news-sources.json").write_text(json.dumps({"rss": [{"id": "meu", "name": "Meu", "url": "https://feeds.meu.com/r.xml"}], "gdelt": []}))
    assert [s["id"] for s in news.load_sources(config)["rss"]] == ["meu"]
    (tmp_path / "news-sources.json").write_text(json.dumps({"rss": [{"id": "xx", "name": "X", "url": "http://inseguro.com/r"}]}))
    with pytest.raises(ValueError, match="https"):
        news.load_sources(config)


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://127.0.0.1/rss.xml",
        "https://[::1]/rss.xml",
        "https://localhost/rss.xml",
        "https://sub.localhost/rss.xml",
        "https://169.254.169.254/latest/meta-data/",
        "https://[fe80::1]/rss.xml",
        "https://10.0.0.5/rss.xml",
        "https://172.16.0.1/rss.xml",
        "https://192.168.1.10/rss.xml",
        "https://[fc00::1]/rss.xml",
        "https://0.0.0.0/rss.xml",
        "https://8.8.8.8/rss.xml",
        "https://0177.0.0.1/rss.xml",
        "https://2130706433/rss.xml",
        "https://printer.local/rss.xml",
        "https://metadata.internal/rss.xml",
        "https://user:pass@feeds.example.com/rss.xml",
    ],
)
def test_local_news_sources_override_rejects_ips_loopback_link_local_and_private_hosts(
    tmp_path, monkeypatch, bad_url
):
    from pathlib import Path

    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path))
    config = Path(news.__file__).resolve().parents[2] / "config"
    (tmp_path / "news-sources.json").write_text(
        json.dumps({"rss": [{"id": "bad_src", "name": "Bad", "url": bad_url}], "gdelt": []}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        news.load_sources(config)
    assert news._host_allowed(bad_url, "https://feeds.example.com/rss.xml") is False
