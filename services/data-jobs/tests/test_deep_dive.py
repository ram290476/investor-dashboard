"""Deep-dive catalog, NHTSA aggregation, manual gating, and the forecast placeholder."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

import company_ir as ir
import deep_dive as dd
import deep_dive_sources as src

SGO_HEADER = (
    "Report ID,Report Version,Reporting Entity,Report Month,Report Year,Crash With,"
    "SV Contact Area - Rear,SV Contact Area - Left,SV Contact Area - Front,SV Pre-Crash Movement\n"
)


def _csv(*rows: str) -> str:
    return SGO_HEADER + "\n".join(rows) + "\n"


def test_packaged_catalog_deep_dive_is_valid_and_metrics_stay_proposed():
    catalog = ir.load_catalog("TSLA")
    assert ir.validate_catalog(catalog) == []
    assert catalog["deep_dive"]["sections"]
    assert all(item["status"] == "proposed" for item in catalog["metrics"])
    assert all(item.get("approved_by") in (None, "") for item in catalog["metrics"])
    nvda = ir.load_catalog("NVDA")
    assert ir.validate_catalog(nvda) == []
    assert nvda["deep_dive"]["sections"]
    assert dd.assemble_deep_dive(nvda, [])["sections"]
    for ticker in (
        "TSLA", "SPCX", "NVDA", "AMZN", "GOOG", "AAPL", "PLTR", "QS", "BYND", "META", "MRVL", "EVGO",
    ):
        loaded = ir.load_catalog(ticker)
        assert ir.validate_catalog(loaded) == [], ticker
        assert loaded["deep_dive"]["sections"]
        assert all(item["status"] == "proposed" and item.get("approved_by") in (None, "") for item in loaded["metrics"])
    source = Path(dd.__file__).read_text()
    assert "TSLA" not in source
    assert '== "TSLA"' not in source
    assert "SPCX" not in source
    assert "SpaceX" not in source
    patterns = Path(dd.__file__).resolve().parent.joinpath("pattern_recognition.py").read_text()
    assert "TSLA" not in patterns and "SPCX" not in patterns
    assert "top-track" not in source.lower() and "top tracked" not in source.lower()
    assert "top-track" not in patterns.lower() and "top tracked" not in patterns.lower()


def test_spcx_deep_dive_is_catalog_data_and_stays_proposed():
    catalog = ir.load_catalog("SPCX")
    assert ir.validate_catalog(catalog) == []
    assert all(item["status"] == "proposed" for item in catalog["metrics"])
    notes = " ".join(catalog["deep_dive"]["name_notes"])
    assert "Terraform" in notes and "unconfirmed" in notes
    assert "Starmind" in notes and "Starshield" in notes
    document = dd.assemble_deep_dive(catalog, [], generated_at="2026-10-19T00:00:00Z")
    assert document["model_status"] == "placeholder"
    assert document["forecast"]["model_id"] == "seasonal_naive_v0"
    assert document["forecast"]["consensus"] is None
    ids = [section["id"] for section in document["sections"]]
    for required in (
        "scoreboard", "forecast", "launches", "projected-launches", "terraform",
        "factories", "starship", "starlink", "starmind", "ai-deals", "revenue",
    ):
        assert required in ids
    forecast = document["forecast"]["segments"]
    assert [segment["id"] for segment in forecast] == [
        "launch", "starlink", "starmind", "starship", "ai", "total",
    ]
    total = forecast[-1]
    assert all(point.get("band_low") is None for metric in total["metrics"] for point in metric["forecast"])


def test_optional_section_headline_passes_through():
    catalog = ir.load_catalog("TSLA")
    headlines = {section["id"]: section.get("headline") for section in catalog["deep_dive"]["sections"]}
    assert headlines["robotaxi"] == "robotaxi_fleet"
    assert headlines["forecast"] == "revenue_gaap"
    assert headlines["scoreboard"] == "total_deliveries"
    document = dd.assemble_deep_dive(catalog, [])
    assert document["sections"][0]["headline"] == "total_deliveries"
    spcx = ir.load_catalog("SPCX")
    spcx_headlines = {section["id"]: section.get("headline") for section in spcx["deep_dive"]["sections"]}
    assert spcx_headlines["launches"] == "total_launches"
    assert spcx_headlines["starlink"] == "starlink_subscribers"
    errors = dd.validate_deep_dive({
        "sections": [{
            "id": "a",
            "title": "A",
            "headline": "Not A Metric",
            "panels": [{"id": "p", "kind": "table", "title": "P"}],
        }],
    })
    assert any("headline" in error for error in errors)
    assert dd.validate_deep_dive({
        "sections": [{
            "id": "a",
            "title": "A",
            "panels": [{"id": "p", "kind": "table", "title": "P"}],
        }],
    }) == []


def test_sgo_parser_dedupes_versions_and_ignores_other_entities():
    text = _csv(
        "1,1,Example Motors,8,2026,Passenger Car,Y,,,,Stopped",
        "1,3,Example Motors,8,2026,Pedestrian,,,,,",
        "2,1,Other Automaker,8,2026,Passenger Car,Y,,,,Stopped",
        "3,1,Example Motors,9,2026,Pole / Tree,,,,,",
    )
    parsed = dd.parse_sgo_csv(text, reporting_entity="Example", mode="ads")
    assert parsed["matched"] == 2
    assert parsed["counts"] == {"2026-08": 1, "2026-09": 1}
    assert parsed["by_kind"]["2026-08"] == {"vulnerable_road_user": 1}
    assert parsed["by_kind"]["2026-09"] == {"fixed_object": 1}
    assert "VIN" not in json.dumps(parsed)


def test_crash_kinds_use_structured_fields_only():
    assert dd.classify_crash({"Crash With": "Bicycle"}) == "vulnerable_road_user"
    assert dd.classify_crash({"Crash With": "Passenger Car", "SV Contact Area - Rear": "Y"}) == "rear_contact"
    assert dd.classify_crash({"Crash With": "Passenger Car", "SV Contact Area - Left": "Y"}) == "side_contact"
    assert dd.classify_crash({"SV Pre-Crash Movement": "Turning left"}) == "intersection"
    assert dd.classify_crash({"Crash With": "Other, see Narrative", "Narrative": "rear ended"}) == "other"


def test_manual_entries_cannot_be_approved_and_need_a_source():
    approved = dd.normalize_manual_entry({
        "metric_id": "robotaxi_fleet",
        "period": "2026Q2",
        "value": 10,
        "confidence": "low",
        "source_url": "https://www.sec.gov/Archives/edgar/data/example",
        "status": "approved",
        "approved_by": "someone",
        "dimensions": {"place": "Austin"},
    })
    assert approved["approval_state"] == "proposed"
    assert approved["approved"] is False
    assert dd.normalize_manual_entry({
        "metric_id": "robotaxi_fleet",
        "period": "2026Q2",
        "value": 10,
        "source_url": "http://insecure.example/note",
    }) is None
    series = dd.series_from_manual([approved])
    assert series[0]["source_kind"] == "manual"
    assert series[0]["points"][0]["dimensions"]["place"] == "Austin"


def test_forecast_is_a_labeled_placeholder_and_does_not_invent_bands():
    catalog = {
        "ticker": "EX",
        "metrics": [{
            "metric_id": "revenue_gaap",
            "display_name": "Revenue",
            "unit": "USD",
            "status": "proposed",
            "disclosure_status": "numeric",
        }],
        "deep_dive": {
            "sections": [{"id": "forecast", "title": "Forecast", "panels": [
                {"id": "forecast", "kind": "forecast-band", "title": "Forecast"},
            ]}],
            "forecast": {"segments": [
                {"id": "total", "label": "Total", "revenue_metric": "revenue_gaap", "eps_metric": "eps_diluted"},
            ]},
        },
    }
    rows = [
        {"metric_id": "revenue_gaap", "fiscal_period": "2025Q3", "value": 20},
        {"metric_id": "revenue_gaap", "fiscal_period": "2026Q2", "value": 28},
    ]
    document = dd.assemble_deep_dive(catalog, rows, generated_at="2026-10-19T00:00:00Z")
    forecast = document["forecast"]
    assert forecast["model_status"] == "placeholder"
    assert "not a real forecast model" in forecast["disclaimer"]
    assert forecast["consensus"] is None
    revenue = forecast["segments"][0]["metrics"][0]
    assert revenue["actuals"][-1]["approval_state"] == "proposed"
    by_period = {point["period"]: point for point in revenue["forecast"]}
    assert by_period["2026Q3"]["value"] == 20
    assert by_period["2026Q3"]["baseline_period"] == "2025Q3"
    assert by_period["2026Q3"]["band_low"] is None
    assert by_period["2026Q3"]["confidence"] == "placeholder"
    assert by_period["2027Q1"]["reported"] is False
    earnings = forecast["segments"][0]["metrics"][1]
    assert earnings["empty_label"] == "Not yet disclosed"
    assert document["sections"][0]["panels"][0]["forecast"]["model_id"] == "seasonal_naive_v0"


def test_empty_panels_say_not_disclosed_and_do_not_zero_fill():
    catalog = ir.load_catalog("TSLA")
    document = dd.assemble_deep_dive(catalog, [], generated_at="2026-10-19T00:00:00Z")
    scoreboard = document["sections"][0]["panels"][0]
    fleet = next(tile for tile in scoreboard["kpis"] if tile["metric_id"] == "robotaxi_fleet")
    assert fleet["value"] is None
    assert fleet["empty_label"] == "Not yet disclosed"
    assert fleet["sparkline"] == []
    nhtsa = next(tile for tile in scoreboard["kpis"] if tile["metric_id"] == "nhtsa_sgo_ads")
    assert nhtsa["empty_label"] == "Not yet collected"


def test_collect_writes_proposed_counts_and_serve_publishes_them():
    text = _csv(
        "9,1,Example Motors,7,2026,Passenger Car,Y,,,,Stopped",
        "9,2,Example Motors,7,2026,Passenger Car,,,Y,,Stopped",
    )
    catalog = {
        "ticker": "EX",
        "metrics": [],
        "deep_dive": {
            "sections": [{"id": "reports", "title": "Reports", "panels": [
                {"id": "nhtsa", "kind": "trend-bars", "title": "Reports", "modes": [
                    {"id": "ads", "label": "ADS", "metric_id": "sgo_ads"},
                ]},
            ]}],
            "sources": [{
                "id": "nhtsa_sgo",
                "reporting_entity": "Example",
                "outputs": {"ads": "sgo_ads"},
                "series_breaks": [{"period": "2025-06", "note": "Thresholds changed."}],
            }],
        },
    }
    store = {}

    def fetch(url: str) -> str:
        assert url.startswith("https://static.nhtsa.gov/")
        return text if url.endswith("ADS.csv") else ""

    result = dd.run_collect(
        {},
        fetch=fetch,
        read_json=lambda key: store.get(key),
        write_json=lambda key, obj: store.__setitem__(key, obj),
        tickers=["EX"],
        load_catalog=lambda ticker: catalog if ticker == "EX" else {},
        now="2026-10-19T12:00:00Z",
    )
    assert result["tickers"] == ["EX"]
    assert result["run_status"] == "ok"
    saved = store[dd.observations_key("EX")]
    series = saved["series"][0]
    assert series["approval_state"] == "proposed"
    assert series["approved"] is False
    assert series["points"] == [{"period": "2026-07", "value": 1, "reported": True}]
    assert series["breakdowns"][0]["kind"] == "front_contact"
    assert saved["forecast_model"]["model_status"] == "placeholder"
    mode = dd.assemble_deep_dive(catalog, [], saved)["sections"][0]["panels"][0]["modes"][0]
    assert mode["series"][0]["points"][0]["value"] == 1
    assert mode["series"][0]["approved"] is False


def test_serve_attaches_the_catalog_deep_dive_and_leaves_other_tickers_alone():
    store = {}

    def read_json(key):
        return store.get(key)

    def write_json(key, obj):
        store[key] = obj

    served = ir.run_serve(
        {"tickers": ["TSLA", "NVDA", "QQQ"], "run_status": "ok"},
        read_json=read_json,
        write_json=write_json,
        now="2026-10-19T12:00:00Z",
    )
    assert served["tickers"] == ["TSLA", "NVDA", "QQQ"]
    tesla = store[ir.serving_stock_key("TSLA")]
    nvidia = store[ir.serving_stock_key("NVDA")]
    index = store[ir.serving_stock_key("QQQ")]
    assert tesla["deep_dive"]["title"] == "Deep dive"
    assert tesla["deep_dive"]["model_status"] == "placeholder"
    assert nvidia["deep_dive"]["sections"]
    assert "deep_dive" not in index
    public = ir.public_stock_document(tesla, "TSLA")
    assert public["deep_dive"]["sections"]


def test_company_metric_keeps_its_review_state_inside_the_deep_dive():
    catalog = ir.load_catalog("TSLA")
    rows = [{
        "metric_id": "total_deliveries",
        "fiscal_period": "2026Q3",
        "value": 486532,
        "unit": "vehicles",
        "source_url": "https://www.sec.gov/Archives/edgar/data/fixture",
        "confidence": 0.95,
    }]
    reviewed = ir.set_catalog_status(catalog, "total_deliveries", "approved", "ram", "2026-10-09T00:00:00Z")
    document = dd.assemble_deep_dive(reviewed, rows)
    tile = next(
        item for item in document["sections"][0]["panels"][0]["kpis"] if item["metric_id"] == "total_deliveries"
    )
    assert tile["value"] == 486532
    assert tile["approved"] is True
    assert tile["approval_state"] == "approved"
    pending = dd.assemble_deep_dive(catalog, rows)
    pending_tile = next(
        item for item in pending["sections"][0]["panels"][0]["kpis"] if item["metric_id"] == "total_deliveries"
    )
    assert pending_tile["approved"] is False
    assert pending_tile["approval_state"] == "proposed"


def test_api_passes_the_deep_dive_block_through():
    import prefs_api

    published = prefs_api._public_stock({
        "metrics": [],
        "deep_dive": {"title": "Deep dive", "sections": [{"id": "scoreboard", "panels": []}]},
    }, "EX")
    assert published["deep_dive"]["title"] == "Deep dive"
    assert "deep_dive" not in prefs_api._public_stock({"metrics": []}, "EX")


def test_collect_with_no_deep_dive_catalog_does_not_write():
    result = dd.run_collect(
        {},
        fetch=lambda url: "unused",
        read_json=lambda key: None,
        write_json=lambda key, obj: (_ for _ in ()).throw(AssertionError(key)),
        tickers=["NVDA"],
        load_catalog=lambda ticker: {"ticker": ticker, "metrics": []},
        now="2026-10-19T12:00:00Z",
    )
    assert result["tickers"] == []


def _launch(net, name, vehicle, mission, orbit, outcome, *, reused=None, flight=None):
    rocket = {"configuration": {"full_name": vehicle}}
    if reused is not None:
        rocket["launcher_stage"] = [{"reused": reused, "launcher_flight_number": flight}]
    return {
        "name": name,
        "net": net,
        "url": f"https://ll.thespacedevs.com/2.3.0/launches/{name.split()[0].lower()}/",
        "rocket": rocket,
        "mission": {"name": mission, "orbit": {"name": orbit}, "agencies": [{"name": "Customer"}]},
        "status": {"name": outcome},
    }


def _launch_source():
    return {
        "id": "launch_library",
        "lsp_name": "Example Launch",
        "base_url": "https://ll.thespacedevs.com/2.3.0",
        "page_limit": 2,
        "max_pages": 2,
        "schedule_limit": 5,
        "total_metric": "total_launches",
        "projected_metric": "launch_count_projected",
        "schedule_metric": "launches_schedule",
        "vehicles": [
            {"id": "heavy", "metric_id": "launch_heavy", "terms": ["heavy"]},
            {"id": "ship", "metric_id": "launch_ship", "flights_metric": "ship_flights", "terms": ["ship"]},
            {"id": "nine", "metric_id": "launch_nine", "terms": ["nine"]},
        ],
    }


def _previous_launches():
    return [
        _launch(
            "2026-01-15T00:00:00Z", "Heavy One", "Example Heavy", "One", "LEO", "Launch Successful",
            reused=True, flight=4,
        ),
        _launch("2026-02-15T00:00:00Z", "Ship Two", "Example Ship", "Two", "LEO", "Launch Successful"),
        _launch(
            "2026-04-02T00:00:00Z", "Nine Three", "Example Nine", "Three", "SSO", "Launch Successful",
            reused=False, flight=1,
        ),
    ]


def test_launch_library_pages_are_keyless_and_stay_proposed():
    source = _launch_source()
    url = src.launch_page_url(source, "previous", 0)
    query = url.split("?", 1)[1]
    assert "mode=normal" in query
    assert "lsp__name=Example+Launch" in query
    assert "api_key" not in url and "token=" not in url and "&key=" not in query
    previous = _previous_launches()
    upcoming = [
        _launch("2026-11-01T00:00:00Z", "Ship Next", "Example Ship", "Next", "LEO", "Go for Launch"),
    ]
    pages = {
        src.launch_page_url(source, "previous", 0): {"results": previous[:2]},
        src.launch_page_url(source, "previous", 2): {"results": previous[2:]},
        src.launch_page_url(source, "upcoming", 0): {"results": upcoming},
    }
    fetched = []

    def fetch(page_url: str) -> str:
        fetched.append(page_url)
        return json.dumps(pages[page_url])

    series, status = src.collect_launches(source, fetch)
    assert status["status"] == "ok"
    assert all("api_key" not in page and "mode=normal" in page for page in fetched)
    by_id = {item["metric_id"]: item for item in series}
    assert by_id["launch_heavy"]["approved"] is False
    assert by_id["launch_heavy"]["points"] == [{"period": "2026Q1", "value": 1, "reported": True}]
    assert by_id["ship_flights"]["points"] == [{"period": "2026Q1", "value": 1, "reported": True}]
    assert by_id["launch_nine"]["points"] == [{"period": "2026Q2", "value": 1, "reported": True}]
    assert by_id["total_launches"]["points"] == [
        {"period": "2026Q1", "value": 2, "reported": True},
        {"period": "2026Q2", "value": 1, "reported": True},
    ]
    assert by_id["launch_count_projected"]["points"] == [{"period": "2026Q4", "value": 1, "reported": True}]
    assert "forecast model" in by_id["launch_count_projected"]["notes"][0]
    schedule = by_id["launches_schedule"]["points"]
    boosters = {point["dimensions"]["mission"]: point["dimensions"]["booster"] for point in schedule}
    assert boosters["One — Customer"] == "Reused (flight 4)"
    assert boosters["Two — Customer"] == ""
    assert boosters["Three — Customer"] == "New"


def test_a_failed_launch_page_keeps_the_rows_already_read():
    source = _launch_source()
    first = src.launch_page_url(source, "previous", 0)

    def fetch(page_url: str) -> str:
        if page_url == first:
            return json.dumps({"results": _previous_launches()[:2]})
        raise httpx.ConnectError("down")

    series, status = src.collect_launches(source, fetch)
    assert status["status"] == "partial"
    by_id = {item["metric_id"]: item for item in series}
    assert by_id["total_launches"]["points"][0]["value"] == 2
    assert "launch_count_projected" not in by_id


def test_constellation_count_merges_quarters_and_replaces_the_current_one():
    source = {
        "id": "celestrak",
        "url": "https://celestrak.org/NORAD/elements/gp.php?GROUP=example&FORMAT=json",
        "metric_id": "constellation",
        "unit": "satellites",
    }
    previous = {
        "series": [{
            "metric_id": "constellation",
            "source_kind": "celestrak",
            "points": [
                {"period": "2026Q2", "value": 2, "reported": True},
                {"period": "2026Q4", "value": 9, "reported": True},
            ],
        }],
    }
    payload = [{"OBJECT_NAME": "A"}, {"OBJECT_NAME": "B"}, {"OBJECT_NAME": "C"}]
    series, status = src.collect_constellation(
        source, lambda url: json.dumps(payload), "2026-10-19T00:00:00Z", previous,
    )
    assert status["status"] == "ok"
    assert status["rows"] == 3
    assert series[0]["approved"] is False
    assert series[0]["confidence"] == "high"
    assert series[0]["points"] == [
        {"period": "2026Q2", "value": 2, "reported": True},
        {"period": "2026Q4", "value": 3, "reported": True},
    ]
    assert src.parse_constellation_count({"satellites": payload}) == 3


def _estimate_rules():
    return [
        {"metric_id": "orders", "unit": "vehicles", "match": ["hauler"], "quantity": ["order"], "aggregate": "sum"},
        {"metric_id": "fleet", "unit": "vehicles", "match": ["cab"], "quantity": ["fleet"], "aggregate": "max"},
        {
            "metric_id": "storage",
            "unit": "gwh",
            "match": ["pack"],
            "quantity": ["deployed"],
            "units": ["gwh", "mwh"],
        },
        {
            "metric_id": "by_country",
            "kind": "place",
            "unit": "gwh",
            "match": ["deployed"],
            "quantity": ["deployed"],
            "units": ["gwh", "mwh"],
        },
        {
            "metric_id": "miles",
            "kind": "milestone",
            "milestones": [{"id": "pilot-line", "terms": ["pilot line"]}],
        },
        {
            "metric_id": "sites",
            "kind": "site",
            "milestones": [{"id": "construction", "label": "Construction", "terms": ["construction"]}],
        },
        {
            "metric_id": "deals",
            "kind": "deal",
            "match": ["intelligence"],
            "require": ["partnership"],
            "segments": [{"id": "compute", "metric_id": "deals_compute", "terms": ["compute"]}],
        },
    ]


def _article(url, title, published, **extra):
    return {"url": url, "title": title, "published_at": published, "tickers": ["EX"], **extra}


def test_news_estimates_stay_pending_and_do_not_replace_a_reported_figure():
    assert src.contains_term("semiconductor order", "semi", boundary=True) is False
    assert src.contains_term("an ai partnership", "ai", boundary=True) is True
    assert src.contains_term("xai satellite", "ai", boundary=True) is False
    articles = [
        _article(
            "https://news.example/order",
            "Hauler order of 120 vehicles in 2024, not 15%",
            "2026-08-02T00:00:00Z",
            approved=True,
        ),
        _article("http://news.example/insecure", "Hauler order of 999 vehicles", "2026-08-02T00:00:00Z"),
        _article("https://news.example/order", "Hauler order of 7 vehicles", "2026-08-02T00:00:00Z"),
        _article("https://news.example/fleet-a", "Cab fleet of 30 vehicles", "2026-08-03T00:00:00Z"),
        _article("https://news.example/fleet-b", "Cab fleet of 40 vehicles", "2026-08-04T00:00:00Z"),
        _article("https://news.example/pack", "Pack deployed 2.5 GWh", "2026-05-01T00:00:00Z"),
        _article("https://news.example/place", "Storage deployed 500 MWh in Australia", "2026-05-02T00:00:00Z"),
        _article("https://news.example/mile", "Pilot line started", "2026-09-01T00:00:00Z"),
        _article("https://news.example/site", "Construction of the Boca Plant is underway", "2026-06-01T00:00:00Z"),
        _article(
            "https://news.example/deal",
            "Intelligence partnership with Example Labs for compute worth $2 billion",
            "2026-07-01T00:00:00Z",
        ),
        _article("https://news.example/xai", "An xai note without a partnership", "2026-07-02T00:00:00Z"),
    ]
    found = {item["metric_id"]: item for item in src.estimates_from_articles(articles, _estimate_rules())}
    orders = found["orders"]
    assert orders["approved"] is False
    assert orders["approval_state"] == "proposed"
    assert orders["estimate"] is True
    assert orders["confidence"] == "low"
    assert orders["points"][0]["value"] == 120
    assert orders["points"][0]["source_url"] == "https://news.example/order"
    assert found["fleet"]["points"][0]["value"] == 40
    assert found["fleet"]["confidence"] in {"low", "medium"}
    assert found["storage"]["points"][0]["value"] == 2.5
    assert found["storage"]["confidence"] == "medium"
    assert found["storage"]["confidence"] != "high"
    place = found["by_country"]["points"][0]
    assert place["value"] == 0.5
    assert place["dimensions"]["country"] == "Australia"
    assert found["miles"]["points"][0]["dimensions"]["milestone_id"] == "pilot-line"
    assert found["miles"]["approved"] is False
    assert found["sites"]["points"][0]["dimensions"]["site"] == "Boca"
    deal = found["deals"]["points"][0]["dimensions"]
    assert deal["partner"] == "Example Labs"
    assert deal["size"] == "$2 billion"
    assert found["deals_compute"]["points"][0]["value"] == 1
    assert all(item["approved"] is False and item["confidence"] != "high" for item in found.values())

    catalog = {
        "ticker": "EX",
        "metrics": [{
            "metric_id": "orders",
            "display_name": "Orders",
            "unit": "vehicles",
            "status": "approved",
            "disclosure_status": "numeric",
        }],
        "deep_dive": {"sections": [{"id": "score", "title": "Score", "panels": [
            {
                "id": "tiles",
                "kind": "scoreboard",
                "title": "Score",
                "kpis": [{"metric_id": "orders", "label": "Orders"}],
            },
            {"id": "chart", "kind": "trend-bars", "title": "Chart", "series": [
                {"metric_id": "orders", "label": "Orders", "role": "bar"},
            ]},
        ]}]},
    }
    rows = [{"metric_id": "orders", "fiscal_period": "2026Q3", "value": 5, "unit": "vehicles"}]
    document = dd.assemble_deep_dive(catalog, rows, {"series": [orders]})
    tile = document["sections"][0]["panels"][0]["kpis"][0]
    assert tile["value"] == 5
    assert tile["approved"] is True
    assert tile["estimate_value"] == 120
    assert tile.get("estimate_only") is not True
    chart = document["sections"][0]["panels"][1]["series"]
    assert chart[0]["role"] == "bar"
    assert chart[0]["approved"] is True
    assert chart[1]["role"] == "line-dashed"
    assert chart[1]["estimate"] is True
    assert chart[1]["approved"] is False
    assert chart[1]["label"] == "Orders estimate"


def test_energy_topics_tag_only_the_catalog_ticker():
    block = {"sources": [
        {
            "id": "news_topics",
            "metric_id": "energy_news",
            "window_days": 90,
            "topics": [{"id": "pack", "label": "Pack", "terms": ["megapack"]}],
        },
        {"id": "news_estimates", "rules": _estimate_rules()[:1]},
    ]}
    rows = [
        _article(
            "https://news.example/pack-ex", "Megapack installed", "2026-09-01T00:00:00Z",
            sentiment_score=0.5, topics=["launch"],
        ),
        {
            "url": "https://news.example/other",
            "title": "Megapack elsewhere",
            "published_at": "2026-09-01T00:00:00Z",
            "tickers": ["OTHER"],
            "topics": [],
        },
    ]
    catalogs = {"EX": {"deep_dive": block}, "OTHER": {"metrics": []}}
    tagged = src.tag_catalog_topics(rows, src.topic_rules_for(catalogs))
    assert tagged[0]["topics"] == ["launch", "energy:pack"]
    assert tagged[1]["topics"] == []
    rollup = src.build_news_rollup([tagged[0]], block, "2026-10-19T00:00:00Z")
    point = rollup["topics"][0]["points"][0]
    assert point["value"] == 1
    assert point["dimensions"]["topic"] == "Pack"
    assert point["dimensions"]["sentiment"] == "0.50"
    assert rollup["topics"][0]["estimate"] is False
    assert rollup["estimates"] == []
    written = {}
    saved = dd.write_news_rollups(
        ["EX", "OTHER"],
        tagged,
        lambda ticker: catalogs.get(ticker, {}),
        lambda key, obj: written.__setitem__(key, obj),
        "2026-10-19T00:00:00Z",
    )
    assert saved == ["EX"]
    assert set(written) == {"curated/news_topics/ticker=EX/topics.json"}
    fresh = dd.prepare_news_articles(rows, ["EX"], lambda ticker: catalogs.get(ticker, {}))
    assert "energy:pack" in fresh[0]["topics"]


def test_a_headline_locks_once_and_compares_after_the_actual():
    catalog = {
        "ticker": "EX",
        "metrics": [{"metric_id": "revenue", "display_name": "Revenue", "unit": "USD", "status": "proposed"}],
        "deep_dive": {
            "sections": [{"id": "forecast", "title": "Forecast", "panels": [
                {"id": "forecast", "kind": "forecast-band", "title": "Forecast"},
            ]}],
            "forecast": {"segments": [{"id": "total", "label": "Total", "revenue_metric": "revenue"}]},
        },
    }
    early = [
        {"metric_id": "revenue", "fiscal_period": "2025Q3", "value": 20},
        {"metric_id": "revenue", "fiscal_period": "2026Q2", "value": 28},
    ]
    first = dd.assemble_deep_dive(
        catalog, early, generated_at="2026-08-01T00:00:00Z", projections=[], lock_projections=True,
    )
    stored = first["forecast"]["stored_headlines"]
    assert stored == [{
        "segment_id": "total",
        "segment_label": "Total",
        "field": "revenue",
        "metric_id": "revenue",
        "period": "2026Q3",
        "value": 20,
        "unit": "USD",
        "stored_at": "2026-08-01T00:00:00Z",
        "model_id": "seasonal_naive_v0",
        "model_status": "placeholder",
        "approval_state": "proposed",
    }]
    assert first["forecast"]["prior_projection"] == []
    assert "stored when deep-dive collect runs" in first["forecast"]["prior_projection_note"]
    changed = dd.placeholder_forecast(catalog["deep_dive"]["forecast"], {
        "revenue": {"unit": "USD", "points": [
            {"period": "2025Q3", "value": 99, "reported": True},
            {"period": "2026Q2", "value": 28, "reported": True},
        ]},
    })
    kept = dd.lock_headlines(changed, stored, "2026-09-01T00:00:00Z")
    assert kept[0]["value"] == 20
    later_rows = [*early, {"metric_id": "revenue", "fiscal_period": "2026Q3", "value": 25}]
    second = dd.assemble_deep_dive(
        catalog, later_rows, generated_at="2026-11-01T00:00:00Z", projections=stored, lock_projections=True,
    )
    compared = second["forecast"]["prior_projection"]
    match = next(row for row in compared if row["period"] == "2026Q3")
    assert match["projected"] == 20
    assert match["actual"] == 25
    assert match["delta"] == 5
    assert any(row["period"] == "2026Q3" and row["value"] == 20 for row in second["forecast"]["stored_headlines"])


def _free_catalog():
    return {
        "ticker": "EX",
        "metrics": [{"metric_id": "revenue", "display_name": "Revenue", "unit": "USD", "status": "proposed"}],
        "deep_dive": {
            "sections": [{"id": "launches", "title": "Launches", "panels": [
                {"id": "counts", "kind": "trend-bars", "title": "Counts", "series": [
                    {"metric_id": "total_launches", "label": "Launches", "role": "bar"},
                ]},
            ]}],
            "forecast": {"segments": [{"id": "total", "label": "Total", "revenue_metric": "revenue"}]},
            "sources": [{**_launch_source(), "page_limit": 100, "max_pages": 1}, {
                "id": "celestrak",
                "url": "https://celestrak.org/example.json",
                "metric_id": "constellation",
                "unit": "satellites",
            }],
        },
    }


def test_collect_uses_free_sources_only_when_the_catalog_declares_them():
    store = {
        "curated/company_metrics/ticker=EX/observations.json": {"rows": [
            {"metric_id": "revenue", "fiscal_period": "2025Q3", "value": 20},
            {"metric_id": "revenue", "fiscal_period": "2026Q2", "value": 28},
        ]},
    }
    fetched = []

    def fetch(url: str) -> str:
        fetched.append(url)
        if "launches/upcoming" in url:
            raise httpx.ConnectError("down")
        if "launches/previous" in url and "offset=0" in url:
            return json.dumps({"results": _previous_launches()})
        if "launches/previous" in url:
            return json.dumps({"results": []})
        if "celestrak.org" in url:
            return json.dumps([{"OBJECT_NAME": "A"}, {"OBJECT_NAME": "B"}])
        raise AssertionError(url)

    result = dd.run_collect(
        {},
        fetch=fetch,
        read_json=lambda key: store.get(key),
        write_json=lambda key, obj: store.__setitem__(key, obj),
        tickers=["EX"],
        load_catalog=lambda ticker: _free_catalog() if ticker == "EX" else {},
        now="2026-10-19T12:00:00Z",
    )
    assert result["run_status"] == "ok"
    launch_status = next(item for item in result["sources"] if item["id"] == "launch_library")
    assert launch_status["status"] == "partial"
    assert all("nhtsa" not in url and "api_key" not in url for url in fetched)
    saved = store[dd.observations_key("EX")]
    kinds = {item["source_kind"] for item in saved["series"]}
    assert "launch_library" in kinds
    assert "celestrak" in kinds
    assert saved["stored_headlines"][0]["period"] == "2026Q3"
    assert saved["stored_headlines"][0]["value"] == 20
    quiet = dd.run_collect(
        {},
        fetch=lambda url: (_ for _ in ()).throw(AssertionError(url)),
        read_json=lambda key: None,
        write_json=lambda key, obj: store.__setitem__(key, obj),
        tickers=["EX"],
        load_catalog=lambda ticker: {
            "ticker": "EX",
            "metrics": [],
            "deep_dive": {"sections": [{"id": "only", "title": "Only", "panels": [
                {"id": "only", "kind": "table", "title": "Only"},
            ]}], "sources": [{"id": "news_estimates", "rules": []}]},
        },
        now="2026-10-19T12:00:00Z",
    )
    assert quiet["run_status"] == "ok"


def test_packaged_free_sources_validate_and_name_no_ticker_in_code():
    for ticker, source_id in (("TSLA", "news_topics"), ("SPCX", "launch_library")):
        catalog = ir.load_catalog(ticker)
        assert ir.validate_catalog(catalog) == []
        ids = [item["id"] for item in catalog["deep_dive"]["sources"]]
        assert source_id in ids
        assert "news_estimates" in ids
    notes = json.dumps(ir.load_catalog("TSLA")["deep_dive"]) + json.dumps(ir.load_catalog("SPCX")["deep_dive"])
    assert "launch-library key" not in notes
    assert "does not yet tag" not in notes
    for module in (dd, src):
        text = Path(module.__file__).read_text()
        assert "TSLA" not in text
        assert "SPCX" not in text
        assert "SpaceX" not in text
        assert "Tesla" not in text
    root = Path(__file__).resolve().parents[3]
    jobs = (root / "infra/terraform/variables.tf").read_text()
    news = jobs.split("news-sentiment = {", 1)[1].split("hourly-prices = {", 1)[0]
    assert '"curated/news_topics/"' in news.split("write_prefixes", 1)[1].split("api_keys", 1)[0]
    assert '"curated/"' not in news
    collect = jobs.split("deep-dive-collect = {", 1)[1].split("short-interest = {", 1)[0]
    reads = collect.split("read_prefixes", 1)[1].split("write_prefixes", 1)[0]
    writes = collect.split("write_prefixes", 1)[1].split("api_keys", 1)[0]
    for prefix in ("manual/deep_dive/", "curated/deep_dive/", "curated/company_metrics/", "curated/news_topics/"):
        assert f'"{prefix}"' in reads
    assert writes.strip().startswith("= [\"curated/deep_dive/\"]")
    assert "api_keys       = []" in collect
    serve = jobs.split("q2-company-ir-serve = {", 1)[1].split("deep-dive-collect = {", 1)[0]
    assert '"curated/news_topics/"' in serve.split("read_prefixes", 1)[1].split("write_prefixes", 1)[0]
    assert 'write_prefixes = ["serving/stock/"]' in serve
    role = (root / "infra/terraform/modules/jobs/main.tf").read_text()
    assert "permissions_boundary = var.permissions_boundary_arn" in role
    assert 'actions   = ["s3:GetObject"]' in role
    assert 'actions   = ["s3:PutObject"]' in role
    assert "vpc_config" not in role
    from http_client import ALLOWED_HOSTS

    assert "ll.thespacedevs.com" in ALLOWED_HOSTS
    assert "celestrak.org" in ALLOWED_HOSTS
    assert "www.dmv.ca.gov" in ALLOWED_HOSTS
    assert "www.cpuc.ca.gov" in ALLOWED_HOSTS
    assert "www.txdmv.gov" in ALLOWED_HOSTS
    assert "data.ca.gov" in ALLOWED_HOSTS
    assert "publish.data.ca.gov" in ALLOWED_HOSTS
    assert "83025b28472d6aa2bf5ae59f3724aa78.us.r2.cloudflarestorage.com" in ALLOWED_HOSTS


_DMV_HTML = """
<h2>Permit Holders (Testing with a Driver)</h2>
<ul><li>EXAMPLE MOTORS LLC</li><li>OTHER CO</li></ul>
<h2>Permit Holders (Driverless Testing)</h2>
<ul><li>OTHER CO</li></ul>
<h2>Permit Holders (Deployment)</h2>
<ul><li>OTHER CO</li></ul>
"""
_CPUC_HTML = """
<table>
<tr><td>TCP 1</td><td>Other Carrier</td><td>Driverless Deployment</td></tr>
<tr><td>TCP 2</td><td>Example Motors LLC</td><td>Drivered Pilot</td></tr>
</table>
"""
_TX_HTML = """
<h1>Automated vehicles</h1>
<p>Example Motors</p>
<p>Registered vehicles: 476 as of September 21, 2026.</p>
"""


def _regulator_source():
    return {
        "id": "av_regulator",
        "entities": ["Example Motors"],
        "permits_metric": "av_permits_held",
        "vehicles_metric": "av_registered_vehicles",
        "feeds": [
            {"id": "ca", "kind": "permit_roster", "jurisdiction": "California DMV", "url": "https://regulator.example/dmv"},
            {"id": "cpuc", "kind": "permit_table", "jurisdiction": "California CPUC", "url": "https://regulator.example/cpuc"},
            {"id": "tx", "kind": "stated_count", "jurisdiction": "Texas DMV", "url": "https://regulator.example/tx"},
        ],
    }


def test_av_regulator_counts_permits_and_stated_vehicles_and_stays_pending():
    pages = {
        "https://regulator.example/dmv": _DMV_HTML,
        "https://regulator.example/cpuc": _CPUC_HTML,
        "https://regulator.example/tx": _TX_HTML,
    }
    series, status = src.collect_av_regulator(
        _regulator_source(),
        pages.get,
        "2026-10-19T12:00:00Z",
        None,
    )
    assert status["status"] == "ok"
    assert status["permits"] == 2
    assert status["vehicles"] == 476
    by_id = {item["metric_id"]: item for item in series}
    permits = by_id["av_permits_held"]
    assert permits["points"][0]["source_url"] == "https://regulator.example/dmv"
    assert permits["points"][0]["retrieved_at"] == "2026-10-19T12:00:00Z"
    assert permits["points"][0]["period"] == "2026-10"
    assert permits["points"][0]["value"] == 2
    assert permits["cadence"] == "monthly"
    assert permits["approval_state"] == "proposed"
    assert permits["approved"] is False
    assert by_id["av_permits_held_quarter"]["points"][0]["period"] == "2026Q4"
    assert by_id["av_permits_held_quarter"]["points"][0]["value"] == 2
    assert by_id["av_registered_vehicles"]["points"][0]["value"] == 476
    assert by_id["av_registered_vehicles"]["confidence"] == "low"
    assert by_id["av_registered_vehicles_quarter"]["cadence"] == "quarterly"
    assert all(item["approved"] is False and item["approval_state"] == "proposed" for item in series)
    later, _status = src.collect_av_regulator(
        _regulator_source(),
        pages.get,
        "2026-11-02T12:00:00Z",
        {"series": series},
    )
    later_permits = next(item for item in later if item["metric_id"] == "av_permits_held")
    assert [point["period"] for point in later_permits["points"]] == ["2026-10", "2026-11"]
    quarter = next(item for item in later if item["metric_id"] == "av_permits_held_quarter")
    assert quarter["points"][0]["value"] == 2
    other, other_status = src.collect_av_regulator(
        {**_regulator_source(), "entities": ["Unlisted Carrier"]},
        pages.get,
        "2026-10-19T12:00:00Z",
        None,
    )
    assert other_status["permits"] == 0
    assert other_status["vehicles"] is None
    held = next(item for item in other if item["metric_id"] == "av_permits_held")
    assert held["points"][0]["value"] == 0
    assert all(item["metric_id"] != "av_registered_vehicles" for item in other)

    def fail(_url):
        raise OSError("down")

    kept, failed = src.collect_av_regulator(_regulator_source(), fail, "2026-12-01T00:00:00Z", {"series": series})
    assert failed["status"] == "failed"
    assert any(item["metric_id"] == "av_permits_held" and item["points"][0]["period"] == "2026-10" for item in kept)


def test_regulator_record_sits_beside_the_estimate_and_catalog_order_holds():
    catalog = ir.load_catalog("TSLA")
    assert ir.validate_catalog(catalog) == []
    ids = [section["id"] for section in catalog["deep_dive"]["sections"]]
    assert ids == [
        "scoreboard", "forecast", "robotaxi", "energy", "semi", "chargers", "fsd",
        "vehicles", "optimus", "factories", "energy-secondary", "public-records",
        "revenue-mix", "growth-margin", "operating-income", "government-awards",
    ]
    source_ids = [item["id"] for item in catalog["deep_dive"]["sources"]]
    assert "av_regulator" in source_ids
    robotaxi = next(section for section in catalog["deep_dive"]["sections"] if section["id"] == "robotaxi")
    panel_ids = [panel["id"] for panel in robotaxi["panels"]]
    assert panel_ids.index("robotaxi-fleet") < panel_ids.index("robotaxi-regulator")
    fleet = next(panel for panel in robotaxi["panels"] if panel["id"] == "robotaxi-fleet")
    assert fleet["kpis"][0]["regulator_metric_id"] == "av_registered_vehicles"
    slim = {
        "ticker": "EX",
        "metrics": [],
        "deep_dive": {
            "title": "Deep dive",
            "sections": [{
                "id": "robotaxi",
                "title": "Robotaxi",
                "placement": "primary",
                "panels": [{
                    "id": "fleet",
                    "kind": "trend-bars",
                    "title": "Fleet",
                    "kpis": [{
                        "metric_id": "robotaxi_fleet",
                        "label": "Fleet",
                        "regulator_metric_id": "av_registered_vehicles",
                    }],
                    "series": [],
                }],
            }],
        },
    }
    observations = {
        "series": [
            {
                "metric_id": "robotaxi_fleet",
                "source_kind": "news_estimate",
                "estimate": True,
                "approval_state": "proposed",
                "approved": False,
                "confidence": "low",
                "points": [{"period": "2026Q3", "value": 40, "reported": True, "source_url": "https://news.example/fleet"}],
            },
            {
                "metric_id": "av_registered_vehicles",
                "source_kind": "av_regulator",
                "approval_state": "proposed",
                "approved": False,
                "confidence": "low",
                "source_url": "https://regulator.example/tx",
                "points": [{"period": "2026-10", "value": 476, "reported": True, "source_url": "https://regulator.example/tx"}],
            },
        ],
    }
    document = dd.assemble_deep_dive(slim, [], observations, generated_at="2026-10-19T00:00:00Z")
    tile = document["sections"][0]["panels"][0]["kpis"][0]
    assert tile["estimate_only"] is True
    assert tile["estimate_value"] == 40
    assert tile["regulator_value"] == 476
    assert tile["regulator_period"] == "2026-10"
    assert tile["regulator_source_url"] == "https://regulator.example/tx"
    assert tile["regulator_approval_state"] == "proposed"
    assert tile["approved"] is False
    spcx = [section["id"] for section in ir.load_catalog("SPCX")["deep_dive"]["sections"]]
    assert spcx[:4] == ["scoreboard", "forecast", "launches", "projected-launches"]


def test_satcat_counts_launch_quarters_and_a_failed_fetch_is_not_zero():
    text = (
        "OBJECT_NAME,OBJECT_TYPE,LAUNCH_DATE\n"
        "STARLINK-1,PAY,2026-04-15\n"
        "STARLINK-2,PAY,2026-04-20\n"
        "STARLINK-3,DEB,2026-04-20\n"
        "OTHERSAT,PAY,2026-04-20\n"
        "STARLINK-4,PAY,2026-01-02\n"
    )
    counts = src.satcat_quarter_counts(text, name_prefix="STARLINK", object_types=["PAY"])
    assert counts == {"2026Q1": 1, "2026Q2": 2}
    source = {
        "id": "celestrak",
        "url": "https://celestrak.org/gp.json",
        "metric_id": "constellation",
        "unit": "satellites",
        "deployed_metric": "deployed",
        "satcat_url": "https://celestrak.org/pub/satcat.csv",
        "name_prefix": "STARLINK",
        "object_types": ["PAY"],
    }
    pages = {
        source["url"]: json.dumps([{"OBJECT_NAME": "A"}]),
        source["satcat_url"]: text,
    }
    series, status = src.collect_constellation(source, pages.get, "2026-10-19T00:00:00Z", None)
    by_id = {item["metric_id"]: item for item in series}
    assert status["status"] == "ok"
    assert by_id["constellation"]["points"][-1]["value"] == 1
    assert by_id["deployed"]["approved"] is False
    assert by_id["deployed"]["source_kind"] == "celestrak"
    assert {point["period"]: point["value"] for point in by_id["deployed"]["points"]} == {"2026Q1": 1, "2026Q2": 2}

    def fail_satcat(url):
        if url == source["satcat_url"]:
            raise httpx.ConnectError("down")
        return pages[source["url"]]

    kept, partial = src.collect_constellation(source, fail_satcat, "2026-10-19T00:00:00Z", None)
    assert partial["status"] == "partial"
    assert [item["metric_id"] for item in kept] == ["constellation"]
    assert "zero" in partial["note"].lower()


def test_nhtsa_odi_dedupes_and_keeps_a_partial_result():
    import io
    import zipfile

    source = {
        "id": "nhtsa_odi",
        "make": "EXAMPLE",
        "years": [2025],
        "recalls_metric": "recalls",
        "complaints_metric": "complaints",
        "investigations_metric": "investigations",
        "investigations_url": "https://static.nhtsa.gov/odi/ffdd/inv/FLAT_INV.zip",
    }
    recalls = {
        "results": [
            {"NHTSACampaignNumber": "24V935000", "ReportReceivedDate": "17/12/2024"},
            {"NHTSACampaignNumber": "24V935000", "ReportReceivedDate": "01/02/2025"},
            {"NHTSACampaignNumber": "25V002000", "ReportReceivedDate": "05/06/2025"},
        ]
    }
    complaints = {
        "results": [
            {"odiNumber": "100", "dateComplaintFiled": "10/14/2026"},
            {"odiNumber": "100", "dateComplaintFiled": "10/15/2026"},
            {"odiNumber": "101", "dateComplaintFiled": "05/06/2026"},
        ]
    }
    models = {"results": [{"model": "MODEL A"}, {"model": "MODEL A"}]}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "FLAT_INV.txt",
            "INV9\tEXAMPLE\tx\tx\tx\tx\t20260315\n"
            "INV9\tEXAMPLE\tx\tx\tx\tx\t20260315\n"
            "INV8\tOTHER\tx\tx\tx\tx\t20260315\n",
        )

    def fetch(url):
        if "models" in url:
            return json.dumps(models)
        if "recalls" in url:
            return json.dumps(recalls)
        if "complaints" in url:
            return json.dumps(complaints)
        raise AssertionError(url)

    series, status = src.collect_nhtsa_odi(source, fetch, lambda url: buffer.getvalue(), "2026-10-19T00:00:00Z")
    by_id = {item["metric_id"]: item for item in series}
    assert status["status"] == "ok"
    assert by_id["recalls"]["cadence"] == "monthly"
    assert by_id["recalls"]["approved"] is False
    assert {point["period"]: point["value"] for point in by_id["recalls"]["points"]} == {"2024-12": 1, "2025-06": 1}
    assert {point["period"]: point["value"] for point in by_id["complaints"]["points"]} == {"2026-05": 1, "2026-10": 1}
    assert {point["period"]: point["value"] for point in by_id["investigations"]["points"]} == {"2026-03": 1}

    partial_series, partial = src.collect_nhtsa_odi(
        source,
        fetch,
        lambda url: (_ for _ in ()).throw(OSError("zip")),
        "2026-10-19T00:00:00Z",
    )
    assert partial["status"] == "partial"
    assert "investigations" not in {item["metric_id"] for item in partial_series}
    assert "recalls" in {item["metric_id"] for item in partial_series}


def test_state_registration_counts_sum_a_make_onto_q4():
    source = {
        "id": "state_registrations",
        "makes": ["EXAMPLE"],
        "metric_id": "registered",
        "unit": "vehicles",
        "max_files": 2,
        "package_url": "https://data.ca.gov/api/3/action/package_show?id=example",
    }
    package = {
        "result": {
            "resources": [
                {"format": "CSV", "name": "2019 counts", "url": "https://publish.data.ca.gov/2019.csv"},
                {"format": "CSV", "name": "2025 counts", "url": "https://publish.data.ca.gov/2025.csv"},
                {"format": "CSV", "name": "2024 counts", "url": "https://publish.data.ca.gov/2024.csv"},
            ]
        }
    }
    files = {
        "https://publish.data.ca.gov/2025.csv": (
            "Date,ZIP,Model Year,Fuel,Make,Duty,Vehicles\n"
            "2025-12-31,90001,2024,Electric,EXAMPLE,Light,10\n"
            "2025-12-31,90002,2023,Electric,EXAMPLE,Light,5\n"
            "2025-12-31,90001,2024,Electric,OTHER,Light,100\n"
        ),
        "https://publish.data.ca.gov/2024.csv": (
            "Date,ZIP,Make,Vehicles\n2024-12-31,90001,EXAMPLE,7\n"
        ),
    }
    fetched = []

    def fetch(url):
        fetched.append(url)
        if url == source["package_url"]:
            return json.dumps(package)
        return files[url]

    series, status = src.collect_state_registrations(source, fetch, "2026-10-19T00:00:00Z", None)
    assert status["status"] == "ok"
    assert "2019.csv" not in " ".join(fetched)
    assert series[0]["approved"] is False
    assert series[0]["source_kind"] == "state_registrations"
    assert {point["period"]: point["value"] for point in series[0]["points"]} == {"2024Q4": 7, "2025Q4": 15}
    failed, failed_status = src.collect_state_registrations(
        source,
        lambda url: (_ for _ in ()).throw(httpx.ConnectError("down")),
        "2026-10-19T00:00:00Z",
        None,
    )
    assert failed == []
    assert failed_status["status"] == "failed"


def test_running_sum_skips_a_missing_quarter_and_stays_pending():
    block = {
        "derived": [{
            "metric_id": "semi_production_cumulative",
            "from": "semi_production",
            "op": "running_sum",
            "unit": "vehicles",
        }]
    }
    reported = {
        "metric_id": "semi_production",
        "unit": "vehicles",
        "cadence": "quarterly",
        "source_kind": "manual",
        "source_url": "https://example.test/semi",
        "points": [
            {"period": "2025Q1", "value": 10, "reported": True},
            {"period": "2025Q3", "value": 5, "reported": True},
        ],
    }
    metrics = {"semi_production": reported}
    estimates = {}
    dd._apply_derived(block, metrics, estimates)
    cumulative = metrics["semi_production_cumulative"]
    assert cumulative["approved"] is False
    assert cumulative["estimate"] is False
    assert cumulative["source_kind"] == "derived"
    assert [point["value"] for point in cumulative["points"]] == [10, 15]
    assert [point["period"] for point in cumulative["points"]] == ["2025Q1", "2025Q3"]
    estimate = {
        "metric_id": "semi_production",
        "source_kind": "news_estimate",
        "estimate": True,
        "points": [{"period": "2025Q2", "value": 4, "reported": True}],
    }
    metrics = {}
    estimates = {"semi_production": estimate}
    dd._apply_derived(block, metrics, estimates)
    derived_estimate = estimates["semi_production_cumulative"]
    assert derived_estimate["estimate"] is True
    assert derived_estimate["source_kind"] == "news_estimate"
    assert derived_estimate["approved"] is False
    catalog = ir.load_catalog("TSLA")
    sections = {section["id"] for section in catalog["deep_dive"]["sections"]}
    assert "public-records" in sections
    source_ids = {item["id"] for item in catalog["deep_dive"]["sources"]}
    assert {"nhtsa_odi", "state_registrations"} <= source_ids
    assert catalog["deep_dive"]["derived"][0]["from"] == "semi_production"
    spcx = ir.load_catalog("SPCX")
    assert spcx["xbrl_segments"]["members"]["SpaceMember"] == "revenue_space"
    celestrak = next(item for item in spcx["deep_dive"]["sources"] if item["id"] == "celestrak")
    assert celestrak["deployed_metric"] == "starlink_satellites_deployed"
    assert celestrak["name_prefix"] == "STARLINK"


def test_pattern_detection_is_deterministic_and_not_a_forecast():
    import pattern_recognition as patterns

    assert patterns.detect_patterns([{"period": "2026Q1", "value": 1, "reported": True}]) == []
    growth = patterns.detect_patterns([
        {"period": "2025Q1", "value": 10, "reported": True},
        {"period": "2025Q2", "value": 12, "reported": True},
        {"period": "2025Q3", "value": 15, "reported": True},
        {"period": "2025Q4", "value": 20, "reported": True},
    ])
    assert [item["kind"] for item in growth] == ["growth_streak"]
    rising = [100, 101, 103, 107, 115]
    flags = patterns.detect_patterns([
        {"period": f"2025Q{index}", "value": value, "reported": True} for index, value in enumerate(rising, start=1)
    ])
    kinds = [item["kind"] for item in flags]
    assert kinds[0] in {"unusual_move", "acceleration"}
    assert "acceleration" in kinds
    assert "growth_streak" in kinds
    turned = patterns.detect_patterns([
        {"period": "2025Q1", "value": 100, "reported": True},
        {"period": "2025Q2", "value": 90, "reported": True},
        {"period": "2025Q3", "value": 80, "reported": True},
        {"period": "2025Q4", "value": 70, "reported": True},
        {"period": "2026Q1", "value": 80, "reported": True},
    ])
    assert turned[0]["kind"] == "inflection"
    assert turned[0]["forecast"] is False
    assert turned[0]["detection"] == "pattern"
    assert "not a forecast" in turned[0]["note"].lower()
    jump = patterns.detect_patterns([
        {"period": f"2025Q{index}", "value": value, "reported": True}
        for index, value in enumerate([100, 101, 102, 103, 104, 200], start=1)
    ])
    assert jump[0]["kind"] == "unusual_move"
    assert all(item["forecast"] is False for item in jump)


def test_archetype_panels_keep_patterns_inside_the_panel():
    def entry(metric_id, unit):
        return {
            "metric_id": metric_id,
            "display_name": metric_id,
            "unit": unit,
            "status": "proposed",
            "disclosure_status": "numeric",
        }

    catalog = {
        "ticker": "EX",
        "metrics": [
            entry("sales", "USD"),
            entry("part", "USD"),
            entry("gross", "USD"),
            entry("margin", "ratio"),
            entry("units", "vehicles"),
            entry("stations", "count"),
            entry("filings", "count"),
        ],
        "deep_dive": {
            "title": "Deep dive",
            "sections": [
                {
                    "id": "mix",
                    "title": "Mix",
                    "archetype": "segment_revenue_mix",
                    "headline": "sales",
                    "metrics": ["part"],
                },
                {"id": "units", "title": "Units", "archetype": "unit_volumes", "metrics": ["units"]},
                {"id": "ops", "title": "Operations", "archetype": "operating_kpis", "metrics": ["stations"]},
                {"id": "margin", "title": "Margin", "archetype": "growth_margin", "metrics": ["margin"]},
                {"id": "records", "title": "Records", "archetype": "public_records", "metrics": ["filings"]},
            ],
            "derived": [{
                "metric_id": "margin",
                "op": "ratio",
                "numerator": "gross",
                "denominator": "sales",
                "unit": "ratio",
                "label": "Margin",
            }],
        },
    }
    points = [
        {"period": "2025Q1", "value": 100, "reported": True},
        {"period": "2025Q2", "value": 110, "reported": True},
        {"period": "2025Q3", "value": 130, "reported": True},
        {"period": "2025Q4", "value": 160, "reported": True},
    ]
    observations = {"series": [
        {"metric_id": "sales", "unit": "USD", "approval_state": "proposed", "approved": False, "points": points},
        {"metric_id": "part", "unit": "USD", "approval_state": "proposed", "approved": False, "points": [
            {"period": "2025Q4", "value": 40, "reported": True},
        ]},
        {"metric_id": "gross", "unit": "USD", "approval_state": "proposed", "approved": False, "points": [
            {"period": point["period"], "value": point["value"] / 2, "reported": True} for point in points
        ]},
        {"metric_id": "units", "unit": "vehicles", "approval_state": "proposed", "approved": False, "points": points},
        {"metric_id": "stations", "unit": "count", "approval_state": "proposed", "approved": False, "points": points},
    ]}
    document = dd.assemble_deep_dive(catalog, [], observations, generated_at="2026-10-20T00:00:00Z")
    assert [section["id"] for section in document["sections"]] == ["mix", "units", "ops", "margin", "records"]
    assert all(section["archetype"] for section in document["sections"])
    mix = document["sections"][0]["panels"][0]
    assert mix["kind"] == "stacked-area"
    assert mix["multiples"][0]["share"] == 1
    units = document["sections"][1]["panels"][0]
    assert units["kind"] == "headline-card"
    assert units["kpis"][0]["patterns"]
    assert units["kpis"][0]["patterns"][0]["forecast"] is False
    assert "top" not in " ".join(section["id"] for section in document["sections"])
    margin = document["sections"][3]["panels"][0]["kpis"][0]
    assert margin["value"] == 0.5
    assert margin["approved"] is False
    assert margin["approval_state"] == "proposed"
    empty = document["sections"][4]["panels"][0]
    assert empty["kpis"][0]["value"] is None
    qs = dd.assemble_deep_dive(ir.load_catalog("QS"), [], generated_at="2026-10-20T00:00:00Z")
    qs_mix = qs["sections"][0]["panels"][0]
    assert qs_mix["kind"] == "stacked-area"
    assert qs_mix["empty_label"] == "No revenue segments are reported."
    assert qs["sections"][1]["panels"][0]["kpis"][0]["metric_id"] == "operating_income"


def test_contract_rollup_becomes_a_proposed_series():
    catalog = {
        "ticker": "EX",
        "metrics": [],
        "deep_dive": {
            "sections": [{
                "id": "awards",
                "title": "Awards",
                "archetype": "public_records",
                "metrics": ["gov_obligations"],
            }],
            "sources": [{"id": "usaspending", "metric_id": "gov_obligations", "unit": "USD", "label": "Obligations"}],
        },
    }
    rollup = [{
        "ticker": "EX",
        "by_agency": [
            {"quarter": "FY2026Q1", "obligated": 10},
            {"quarter": "FY2026Q1", "obligated": 5},
            {"quarter": "FY2025Q4", "obligated": 3},
        ],
    }]
    document = dd.assemble_deep_dive(catalog, [], contracts=rollup)
    tile = document["sections"][0]["panels"][0]["kpis"][0]
    assert tile["value"] == 15
    assert tile["period"] == "FY2026Q1"
    assert tile["approved"] is False
    assert dd.shift_period("FY2026Q4", 1) == "FY2027Q1"


def _income_rows(values: list[tuple[str, float]]) -> list[dict]:
    return [
        {
            "metric_id": "operating_income",
            "fiscal_period": period,
            "value": value,
            "unit": "USD",
        }
        for period, value in values
    ]


def test_hide_when_empty_omits_an_operating_income_card_without_points():
    """A catalog section with no reported points is left out. It is not an empty card."""
    catalog = ir.load_catalog("META")
    assert ir.validate_catalog(catalog) == []
    bare = dd.assemble_deep_dive(catalog, [])
    assert "operating-income" not in [section["id"] for section in bare["sections"]]
    one = dd.assemble_deep_dive(catalog, _income_rows([("2026Q3", 100.0)]))
    section = next(item for item in one["sections"] if item["id"] == "operating-income")
    tile = section["panels"][0]["kpis"][0]
    assert tile["value"] == 100.0
    assert tile["qoq"] is None
    assert tile["yoy"] is None
    assert tile["patterns"] == []
    assert tile["approved"] is False
    assert tile["approval_state"] == "proposed"
    assert len(tile["sparkline"]) == 1


def test_new_quarter_changes_operating_income_pattern_flags():
    """Recorded quarters, no network. Flags describe the reported points and are not a forecast."""
    import pattern_recognition as patterns

    meta_before = [
        ("2025Q2", 20441.0),
        ("2025Q3", 20535.0),
        ("2025Q4", 24745.0),
        ("2026Q1", 22872.0),
        ("2026Q2", 18775.0),
    ]
    meta_after = [*meta_before, ("2026Q3", 12988.0)]
    tesla_before = [
        ("2024Q3", 2717.0),
        ("2024Q4", 1583.0),
        ("2025Q1", 399.0),
        ("2025Q2", 923.0),
        ("2025Q3", 1624.0),
        ("2025Q4", 1409.0),
        ("2026Q1", 941.0),
        ("2026Q2", 398.0),
    ]
    tesla_after = [*tesla_before, ("2026Q3", 718.0)]

    def kinds(pairs: list[tuple[str, float]]) -> list[str]:
        points = [{"period": period, "value": value, "reported": True} for period, value in pairs]
        found = patterns.detect_patterns(points)
        assert all(item["forecast"] is False and item["note"] == patterns.PATTERN_NOTE for item in found)
        return [item["kind"] for item in found]

    assert kinds(meta_before) == []
    assert kinds(meta_after) == ["deceleration", "decline_streak"]
    assert kinds(tesla_before) == ["deceleration", "decline_streak"]
    assert kinds(tesla_after) == ["inflection"]
    catalog = ir.load_catalog("TSLA")
    document = dd.assemble_deep_dive(catalog, _income_rows(tesla_after))
    section = next(item for item in document["sections"] if item["id"] == "operating-income")
    tile = section["panels"][0]["kpis"][0]
    assert tile["approved"] is False
    assert [item["kind"] for item in tile["patterns"]] == ["inflection"]
    assert tile["patterns"][0]["forecast"] is False


def _metric_rows(metric_id: str, values: list[tuple[str, float]]) -> list[dict]:
    return [
        {
            "metric_id": metric_id,
            "fiscal_period": period,
            "value": value,
            "unit": "USD",
        }
        for period, value in values
    ]


def test_alphabet_operating_income_card_shows_the_new_decline():
    """Recorded quarters, no network. The consolidated series was not on the page."""
    import pattern_recognition as patterns

    before = [
        ("2025Q3", 31_228_000_000.0),
        ("2025Q4", 35_934_000_000.0),
        ("2026Q1", 39_696_000_000.0),
        ("2026Q2", 40_770_000_000.0),
    ]
    after = [*before, ("2026Q3", 40_576_000_000.0)]

    def kinds(pairs: list[tuple[str, float]]) -> list[str]:
        points = [{"period": period, "value": value, "reported": True} for period, value in pairs]
        found = patterns.detect_patterns(points)
        assert all(item["forecast"] is False and item["note"] == patterns.PATTERN_NOTE for item in found)
        return [item["kind"] for item in found]

    assert kinds(before) == ["growth_streak"]
    assert kinds(after) == ["inflection", "deceleration"]
    catalog = ir.load_catalog("GOOG")
    assert ir.validate_catalog(catalog) == []
    bare = dd.assemble_deep_dive(catalog, [])
    assert "operating-income" not in [section["id"] for section in bare["sections"]]
    one = dd.assemble_deep_dive(catalog, _income_rows([("2026Q3", 40_576_000_000.0)]))
    one_tile = next(item for item in one["sections"] if item["id"] == "operating-income")["panels"][0]["kpis"][0]
    assert one_tile["qoq"] is None
    assert one_tile["yoy"] is None
    assert one_tile["patterns"] == []
    assert len(one_tile["sparkline"]) == 1
    document = dd.assemble_deep_dive(catalog, _income_rows(after))
    section = next(item for item in document["sections"] if item["id"] == "operating-income")
    tile = section["panels"][0]["kpis"][0]
    assert tile["value"] == 40_576_000_000.0
    assert tile["approved"] is False
    assert tile["approval_state"] == "proposed"
    assert [item["kind"] for item in tile["patterns"]] == ["inflection", "deceleration"]
    assert all(item["forecast"] is False for item in tile["patterns"])


def test_evgo_gross_profit_card_shows_the_inflection_and_hides_when_empty():
    """Gross profit is a second card. Operating income stays. An empty series is left out."""
    gross = [
        ("2025Q2", 13_908_000.0),
        ("2025Q3", 12_560_000.0),
        ("2025Q4", 44_986_000.0),
        ("2026Q1", 12_957_000.0),
        ("2026Q2", 7_342_000.0),
        ("2026Q3", 13_608_000.0),
    ]
    income = [
        ("2025Q2", -30_812_000.0),
        ("2025Q3", -34_084_000.0),
        ("2025Q4", -12_367_000.0),
        ("2026Q1", -36_346_000.0),
        ("2026Q2", -40_148_000.0),
        ("2026Q3", -49_444_000.0),
    ]
    catalog = ir.load_catalog("EVGO")
    assert ir.validate_catalog(catalog) == []
    bare = dd.assemble_deep_dive(catalog, [])
    assert "growth-margin" not in [section["id"] for section in bare["sections"]]
    income_only = dd.assemble_deep_dive(catalog, _metric_rows("operating_income", income))
    income_section = next(item for item in income_only["sections"] if item["id"] == "growth-margin")
    assert [panel["kpis"][0]["metric_id"] for panel in income_section["panels"]] == ["operating_income"]
    document = dd.assemble_deep_dive(
        catalog,
        _metric_rows("gross_profit", gross) + _metric_rows("operating_income", income),
    )
    section = next(item for item in document["sections"] if item["id"] == "growth-margin")
    tiles = [panel["kpis"][0] for panel in section["panels"]]
    assert [tile["metric_id"] for tile in tiles] == ["gross_profit", "operating_income"]
    assert [item["kind"] for item in tiles[0]["patterns"]] == ["inflection"]
    assert [item["kind"] for item in tiles[1]["patterns"]] == ["decline_streak"]
    assert all(tile["approved"] is False and tile["approval_state"] == "proposed" for tile in tiles)
    assert all(item["forecast"] is False for tile in tiles for item in tile["patterns"])


def _section_metric_ids(section: dict) -> list[str]:
    found = []
    for key in ("metrics", "detail_metrics"):
        for item in section.get(key) or []:
            if isinstance(item, str):
                found.append(item)
            elif isinstance(item, dict) and item.get("metric_id"):
                found.append(item["metric_id"])
    return found


def _kinds(tile: dict) -> list[str]:
    return [item["kind"] for item in tile["patterns"]]


def test_catalog_collect_set_includes_every_packaged_ticker_and_stays_narrow():
    """The directory is the list. A named event does not grow to the whole catalog."""
    packaged = ir.packaged_catalog_tickers()
    assert "EVGO" in packaged
    chosen = ir.catalog_collect_tickers(["ZZZZ"])
    assert chosen[: len(packaged)] == packaged
    assert "ZZZZ" in chosen
    crowded = ir.catalog_collect_tickers([f"U{index:02d}" for index in range(40)])
    assert crowded[: len(packaged)] == packaged
    assert len(crowded) == ir.COMPANY_IR_MAX_TICKERS
    assert dd.collect_symbols(["TSLA"], ["NVDA"]) == ["NVDA"]
    assert dd.collect_symbols([]) == packaged
    handlers = Path(ir.__file__).read_text() + Path(dd.__file__).read_text()
    assert "catalog_collect_tickers" in handlers


def test_nov17_cards_hide_when_empty_and_keep_metrics_proposed():
    """New companyfacts cards are catalog sections. Diluted EPS is not a card."""
    expected = {
        "AAPL": {"gross-profit": ["gross_profit"]},
        "AMZN": {"net-income": ["net_income_gaap"]},
        "GOOG": {"net-income": ["net_income_gaap"]},
        "EVGO": {"net-income": ["net_income_gaap"]},
        "QS": {"net-income": ["net_income_gaap"]},
        "PLTR": {"gross-profit-net-income": ["gross_profit", "net_income_gaap"]},
        "MRVL": {"gross-profit-net-income": ["gross_profit", "net_income_gaap"]},
        "NVDA": {"consolidated-results": ["gross_profit", "operating_income", "net_income_gaap"]},
    }
    for ticker, sections in expected.items():
        catalog = ir.load_catalog(ticker)
        assert ir.validate_catalog(catalog) == [], ticker
        bare = dd.assemble_deep_dive(catalog, [])
        bare_ids = [section["id"] for section in bare["sections"]]
        for section_id, metric_ids in sections.items():
            assert section_id not in bare_ids
            declared = next(section for section in catalog["deep_dive"]["sections"] if section["id"] == section_id)
            assert _section_metric_ids(declared) == metric_ids
            assert declared.get("hide_when_empty") is True
        for section in catalog["deep_dive"]["sections"]:
            assert "eps_diluted" not in _section_metric_ids(section)
    amazon = ir.load_catalog("AMZN")
    assert all("gross_profit" not in _section_metric_ids(section) for section in amazon["deep_dive"]["sections"])
    spcx = [section["id"] for section in ir.load_catalog("SPCX")["deep_dive"]["sections"]]
    assert "net-income" not in spcx and "gross-profit" not in spcx
    one = dd.assemble_deep_dive(ir.load_catalog("AMZN"), _metric_rows("net_income_gaap", [("2026Q3", 1.0)]))
    tile = next(item for item in one["sections"] if item["id"] == "net-income")["panels"][0]["kpis"][0]
    assert tile["qoq"] is None and tile["yoy"] is None and tile["patterns"] == []
    assert tile["approved"] is False and tile["approval_state"] == "proposed"


def test_nov17_pattern_cards_use_the_recorded_quarters():
    """Recorded quarters, no network. Flags describe those points and are not a forecast."""
    amzn = [
        ("2025Q3", 21_187_000_000.0),
        ("2025Q4", 21_192_000_000.0),
        ("2026Q1", 30_255_000_000.0),
        ("2026Q2", 62_647_000_000.0),
        ("2026Q3", 20_685_000_000.0),
    ]
    goog = [
        ("2025Q3", 34_979_000_000.0),
        ("2025Q4", 34_455_000_000.0),
        ("2026Q1", 62_578_000_000.0),
        ("2026Q2", 112_193_000_000.0),
        ("2026Q3", 26_468_000_000.0),
    ]
    evgo = [
        ("2025Q3", -12_385_000.0),
        ("2025Q4", -4_829_000.0),
        ("2026Q1", -16_420_000.0),
        ("2026Q2", -20_773_000.0),
        ("2026Q3", -20_263_000.0),
    ]
    qs_income = [
        ("2025Q2", -123_586_000.0),
        ("2025Q3", -114_993_000.0),
        ("2025Q4", -110_450_000.0),
        ("2026Q1", -109_179_000.0),
        ("2026Q2", -106_127_000.0),
        ("2026Q3", -92_424_000.0),
    ]
    bynd_income = [
        ("2025Q4", -130_179_000.0),
        ("2026Q1", -41_104_000.0),
        ("2026Q2", -30_806_000.0),
        ("2026Q3", -92_960_000.0),
    ]
    pltr_income = [
        ("2024Q4", 11_043_000.0),
        ("2025Q1", 176_048_000.0),
        ("2025Q2", 269_317_000.0),
        ("2025Q3", 393_256_000.0),
        ("2025Q4", 575_394_000.0),
        ("2026Q1", 753_998_000.0),
        ("2026Q2", 912_004_000.0),
        ("2026Q3", 1_084_840_000.0),
    ]
    apple_gross = [
        ("2026Q1", 69_231_000_000.0),
        ("2026Q2", 54_781_000_000.0),
        ("2026Q3", 54_770_000_000.0),
        ("2026Q4", 54_820_000_000.0),
    ]

    def tile_for(ticker: str, section_id: str, metric_id: str, rows: list[tuple[str, float]]) -> dict:
        document = dd.assemble_deep_dive(ir.load_catalog(ticker), _metric_rows(metric_id, rows))
        section = next(item for item in document["sections"] if item["id"] == section_id)
        return next(panel["kpis"][0] for panel in section["panels"] if panel["kpis"][0]["metric_id"] == metric_id)

    amazon = tile_for("AMZN", "net-income", "net_income_gaap", amzn)
    alphabet = tile_for("GOOG", "net-income", "net_income_gaap", goog)
    evgo_tile = tile_for("EVGO", "net-income", "net_income_gaap", evgo)
    qs_tile = tile_for("QS", "growth-margin", "operating_income", qs_income)
    bynd = tile_for("BYND", "growth-margin", "operating_income", bynd_income)
    palantir = tile_for("PLTR", "growth-margin", "operating_income", pltr_income)
    apple = tile_for("AAPL", "gross-profit", "gross_profit", apple_gross)
    for tile in (amazon, alphabet, evgo_tile, qs_tile, bynd, palantir, apple):
        assert tile["approved"] is False and tile["approval_state"] == "proposed"
        assert all(item["forecast"] is False and "not a forecast" in item["note"].lower() for item in tile["patterns"])
    assert "inflection" in _kinds(amazon) and amazon["value"] == 20_685_000_000.0
    assert "inflection" in _kinds(alphabet) and alphabet["value"] == 26_468_000_000.0
    assert _kinds(evgo_tile) == ["inflection"]
    assert evgo_tile["patterns"][0]["label"] == "Inflection to a narrower loss"
    assert "not a turn to profit" in evgo_tile["patterns"][0]["detail"]
    assert "growth_streak" in _kinds(qs_tile)
    narrower = next(item for item in qs_tile["patterns"] if item["kind"] == "growth_streak")
    assert narrower["label"].startswith("Losses narrowed")
    assert "not a turn to profit" in narrower["detail"]
    qs_notes = next(
        section for section in ir.load_catalog("QS")["deep_dive"]["sections"] if section["id"] == "growth-margin"
    )["notes"]
    assert any("not a profit" in note for note in qs_notes)
    assert "inflection" in _kinds(bynd)
    assert _kinds(palantir) == ["deceleration", "growth_streak"]
    assert _kinds(apple) == ["inflection"]
    assert apple["patterns"][0]["label"] == "Inflection to growth"


def _ratio_catalog() -> dict:
    """Any ticker can declare margin rates. The symbol here is a fixture, not a catalog file."""
    return {
        "ticker": "EX",
        "metrics": [],
        "deep_dive": {
            "sections": [
                {
                    "id": "dollars",
                    "title": "Gross profit",
                    "archetype": "growth_margin",
                    "metrics": ["gross_profit"],
                },
                {
                    "id": "rates",
                    "title": "Margin rates",
                    "archetype": "growth_margin",
                    "hide_when_empty": True,
                    "metrics": ["gross_margin", "operating_margin"],
                },
            ],
            "derived": [
                {
                    "metric_id": "gross_margin",
                    "op": "ratio",
                    "numerator": "gross_profit",
                    "denominator": "revenue_gaap",
                    "unit": "ratio",
                    "label": "Gross margin",
                },
                {
                    "metric_id": "operating_margin",
                    "op": "ratio",
                    "numerator": "operating_income",
                    "denominator": "revenue_gaap",
                    "unit": "ratio",
                    "label": "Operating margin",
                },
            ],
        },
    }


def test_margin_rate_section_flags_a_dip_the_dollar_series_misses():
    """Gross profit can keep rising while the margin turns. The rate card is the one that says so."""
    periods = ["2025Q1", "2025Q2", "2025Q3", "2025Q4", "2026Q1", "2026Q2", "2026Q3"]
    rows = (
        _metric_rows("revenue_gaap", list(zip(periods, [100, 100, 100, 100, 100, 100, 110], strict=True)))
        + _metric_rows("gross_profit", list(zip(periods, [40, 42, 44, 46, 48, 50, 52], strict=True)))
        + _metric_rows("operating_income", list(zip(periods, [10, 12, 14, 16, 18, 20, 30], strict=True)))
    )
    empty = dd.assemble_deep_dive(_ratio_catalog(), [])
    assert "rates" not in [section["id"] for section in empty["sections"]]
    document = dd.assemble_deep_dive(_ratio_catalog(), rows, generated_at="2026-12-08T00:00:00Z")
    dollars = next(section for section in document["sections"] if section["id"] == "dollars")
    gross = dollars["panels"][0]["kpis"][0]
    rates = next(section for section in document["sections"] if section["id"] == "rates")
    by_id = {panel["kpis"][0]["metric_id"]: panel["kpis"][0] for panel in rates["panels"]}
    margin = by_id["gross_margin"]
    operating = by_id["operating_margin"]
    assert "growth_streak" in _kinds(gross)
    assert "inflection" not in _kinds(gross)
    assert round(margin["value"], 4) == round(52 / 110, 4)
    assert margin["qoq"] < 0
    assert "inflection" in _kinds(margin)
    turned = next(item for item in margin["patterns"] if item["kind"] == "inflection")
    assert "decline" in turned["label"].lower()
    assert margin.get("forecast") is not True
    assert all(item["forecast"] is False and "not a forecast" in item["note"].lower() for item in margin["patterns"])
    assert round(operating["value"], 4) == round(30 / 110, 4)
    assert operating["qoq"] > 0
    for tile in (gross, margin, operating):
        assert tile["approved"] is False
        assert tile["approval_state"] == "proposed"
    assert rates["panels"][0]["kind"] == "headline-card"
    assert rates["panels"][0]["table"]["rows"]
    source = Path(dd.__file__).read_text()
    source += Path(dd.__file__).resolve().parent.joinpath("pattern_recognition.py").read_text()
    assert "MRVL" not in source


def test_mrvl_catalog_margin_rates_use_the_recorded_quarter():
    """Recorded companyfacts quarters for the 31 Oct 2026 report. No network. Nothing is approved."""
    catalog = ir.load_catalog("MRVL")
    assert ir.validate_catalog(catalog) == []
    assert all(item["status"] == "proposed" and item.get("approved_by") in (None, "") for item in catalog["metrics"])
    derived = {item["metric_id"]: item for item in catalog["deep_dive"]["derived"]}
    assert derived["gross_margin"]["numerator"] == "gross_profit"
    assert derived["gross_margin"]["denominator"] == "revenue_gaap"
    assert derived["operating_margin"]["numerator"] == "operating_income"
    assert derived["operating_margin"]["denominator"] == "revenue_gaap"
    assert derived["gross_margin"]["op"] == "ratio" and derived["operating_margin"]["op"] == "ratio"
    section = next(item for item in catalog["deep_dive"]["sections"] if item["id"] == "margins")
    assert section["archetype"] == "growth_margin"
    assert _section_metric_ids(section) == ["gross_margin", "operating_margin"]
    assert section.get("hide_when_empty") is True
    periods = ["2026Q1", "2026Q2", "2026Q3", "2026Q4", "2027Q1", "2027Q2", "2027Q3"]
    revenue = [1_895_300_000, 2_006_100_000, 2_074_500_000, 2_218_700_000, 2_417_800_000, 2_739_300_000, 3_155_200_000]
    gross = [952_400_000, 1_010_600_000, 1_069_800_000, 1_147_900_000, 1_260_800_000, 1_455_600_000, 1_667_300_000]
    operating = [270_600_000, 290_100_000, 357_800_000, 404_400_000, 339_400_000, 459_700_000, 643_900_000]
    rows = (
        _metric_rows("revenue_gaap", list(zip(periods, revenue, strict=True)))
        + _metric_rows("gross_profit", list(zip(periods, gross, strict=True)))
        + _metric_rows("operating_income", list(zip(periods, operating, strict=True)))
    )
    document = dd.assemble_deep_dive(catalog, rows, generated_at="2026-12-08T00:00:00Z")
    rates = next(section for section in document["sections"] if section["id"] == "margins")
    tiles = {panel["kpis"][0]["metric_id"]: panel["kpis"][0] for panel in rates["panels"]}
    assert round(tiles["gross_margin"]["value"], 4) == 0.5284
    assert tiles["gross_margin"]["qoq"] < 0
    assert tiles["gross_margin"]["yoy"] > 0
    assert "inflection" in _kinds(tiles["gross_margin"])
    assert round(tiles["operating_margin"]["value"], 4) == 0.2041
    assert tiles["operating_margin"]["qoq"] > 0
    dollars = next(section for section in document["sections"] if section["id"] == "gross-profit-net-income")
    gross_tile = next(
        panel["kpis"][0] for panel in dollars["panels"] if panel["kpis"][0]["metric_id"] == "gross_profit"
    )
    assert "growth_streak" in _kinds(gross_tile)
    assert "acceleration" not in _kinds(gross_tile)
    assert "inflection" not in _kinds(gross_tile)
    for tile in (*tiles.values(), gross_tile):
        assert tile["approved"] is False and tile["approval_state"] == "proposed"
        assert all(item["forecast"] is False for item in tile["patterns"])


def test_nvda_catalog_margin_rates_use_the_recorded_quarter():
    """Recorded companyfacts quarters through the Oct 25, 2026 report. No network. Nothing is approved.

    Dollar gross profit and operating income had a sustained-deceleration flag on the prior
    quarter. The new quarter clears that flag. Gross margin still ticks down, so the rate
    card is not the same fact as the dollar card.
    """
    catalog = ir.load_catalog("NVDA")
    assert ir.validate_catalog(catalog) == []
    assert all(item["status"] == "proposed" and item.get("approved_by") in (None, "") for item in catalog["metrics"])
    derived = {item["metric_id"]: item for item in catalog["deep_dive"]["derived"]}
    assert derived["gross_margin"]["numerator"] == "gross_profit"
    assert derived["gross_margin"]["denominator"] == "revenue_gaap"
    assert derived["operating_margin"]["numerator"] == "operating_income"
    assert derived["operating_margin"]["denominator"] == "revenue_gaap"
    assert derived["gross_margin"]["op"] == "ratio" and derived["operating_margin"]["op"] == "ratio"
    section = next(item for item in catalog["deep_dive"]["sections"] if item["id"] == "margins")
    assert section["archetype"] == "growth_margin"
    assert section["title"] == "Margin rates"
    assert _section_metric_ids(section) == ["gross_margin", "operating_margin"]
    assert section.get("hide_when_empty") is True
    assert "eps_diluted" not in _section_metric_ids(section)
    empty = dd.assemble_deep_dive(catalog, [])
    assert "margins" not in [item["id"] for item in empty["sections"]]
    periods = ["2026Q1", "2026Q2", "2026Q3", "2026Q4", "2027Q1", "2027Q2", "2027Q3"]
    revenue = [
        44_062_000_000, 46_743_000_000, 57_006_000_000, 68_127_000_000,
        81_616_000_000, 96_221_000_000, 115_844_000_000,
    ]
    gross = [
        26_668_000_000, 33_853_000_000, 41_849_000_000, 51_093_000_000,
        61_157_000_000, 72_142_000_000, 86_676_000_000,
    ]
    operating = [
        21_638_000_000, 28_440_000_000, 36_010_000_000, 44_299_000_000,
        53_536_000_000, 63_734_000_000, 77_520_000_000,
    ]

    def recorded(count: int) -> list[dict]:
        window = periods[:count]
        return (
            _metric_rows("revenue_gaap", list(zip(window, revenue[:count], strict=True)))
            + _metric_rows("gross_profit", list(zip(window, gross[:count], strict=True)))
            + _metric_rows("operating_income", list(zip(window, operating[:count], strict=True)))
        )

    prior = dd.assemble_deep_dive(catalog, recorded(6), generated_at="2026-12-15T00:00:00Z")
    prior_dollars = next(item for item in prior["sections"] if item["id"] == "consolidated-results")
    prior_gross = next(
        panel["kpis"][0] for panel in prior_dollars["panels"] if panel["kpis"][0]["metric_id"] == "gross_profit"
    )
    prior_operating = next(
        panel["kpis"][0] for panel in prior_dollars["panels"] if panel["kpis"][0]["metric_id"] == "operating_income"
    )
    assert "deceleration" in _kinds(prior_gross)
    assert "deceleration" in _kinds(prior_operating)

    document = dd.assemble_deep_dive(catalog, recorded(7), generated_at="2026-12-15T00:00:00Z")
    rates = next(item for item in document["sections"] if item["id"] == "margins")
    tiles = {panel["kpis"][0]["metric_id"]: panel["kpis"][0] for panel in rates["panels"]}
    assert tiles["gross_margin"]["period"] == "2027Q3"
    assert round(tiles["gross_margin"]["value"], 4) == 0.7482
    assert tiles["gross_margin"]["qoq"] < 0
    assert tiles["gross_margin"]["yoy"] > 0
    assert _kinds(tiles["gross_margin"]) == []
    assert round(tiles["operating_margin"]["value"], 4) == 0.6692
    assert tiles["operating_margin"]["qoq"] > 0
    assert "growth_streak" in _kinds(tiles["operating_margin"])
    streak = next(item for item in tiles["operating_margin"]["patterns"] if item["kind"] == "growth_streak")
    assert "6 periods" in streak["label"]
    dollars = next(item for item in document["sections"] if item["id"] == "consolidated-results")
    gross_tile = next(
        panel["kpis"][0] for panel in dollars["panels"] if panel["kpis"][0]["metric_id"] == "gross_profit"
    )
    income_tile = next(
        panel["kpis"][0] for panel in dollars["panels"] if panel["kpis"][0]["metric_id"] == "operating_income"
    )
    assert gross_tile["period"] == "2027Q3"
    assert round(gross_tile["qoq"], 4) == 0.2015
    assert _kinds(gross_tile) == ["growth_streak"]
    assert "deceleration" not in _kinds(income_tile)
    assert "growth_streak" in _kinds(income_tile)
    for tile in (*tiles.values(), gross_tile, income_tile):
        assert tile["approved"] is False and tile["approval_state"] == "proposed"
        assert all(item["forecast"] is False and "not a forecast" in item["note"].lower() for item in tile["patterns"])
    assert rates["panels"][0]["kind"] == "headline-card"
