"""PPK QA API v1 contract: deterministic 240-row HTTP regression."""

import base64
import json
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.api.routers.v1.ppk import router
from common.security import TokenPayload, create_access_token


def fixture_rows():
    return [
        {
            "id": i + 1,
            "site_id": "ITB-STAGING-01",
            "base_device_id": "BASE-01",
            "rover_device_id": "ROVER-B1-02",
            "source_pos_sha256": "a" * 64,
            "gps_week": 2440,
            "gps_tow_s": 489621.0 + i * 15,
            "latitude_deg": -6.8671,
            "longitude_deg": 107.5787,
            "ellipsoidal_height_m": 880.0,
            "rtklib_quality": 2,
            "satellite_count": 9,
            "sdn_m": 0.02,
            "sde_m": 0.03,
            "sdu_m": 0.04,
            "sdne_m": None,
            "sdeu_m": None,
            "sdun_m": None,
            "age_s": 0.0,
            "ratio": 0.0,
            "reference_type": "PROVISIONAL_SPP",
            "validation_status": "unvalidated",
            "schema_version": "ppk.qa.solution.v1",
            "base_reference_version_id": 42 if i % 2 else None,
            "created_at": datetime(
                2026, 10, 16, tzinfo=timezone.utc
            ),
        }
        for i in range(240)
    ]


class FakeConnection:
    def __init__(self, rows):
        self.rows = rows

    async def fetch(self, query, *args):
        if "SELECT DISTINCT rover_device_id" in query:
            return [{"rover_device_id": "ROVER-B1-02"}]

        assert "ppk_qa_experimental_solutions" in query

        site, rover, cutoff, week, tow, row_id, limit, upper = args

        assert "base_reference_version_id" in query
        assert "LIMIT $7" in query
        assert "<$8" in query

        descending = "ORDER BY gps_week DESC" in query

        direction = "DESC" if descending else "ASC"
        comparator = "<" if descending else ">"

        assert (
            f"ORDER BY gps_week {direction},"
            f"gps_tow_s {direction},id {direction}"
        ) in query

        assert (
            f"(gps_week,gps_tow_s,id) {comparator} "
            "($4::int,$5::double precision,$6::bigint)"
        ) in query

        def after_cursor(row):
            if week is None:
                return True
            key = (row["gps_week"], row["gps_tow_s"], row["id"])
            cursor_key = (week, tow, row_id)
            return key < cursor_key if descending else key > cursor_key

        selected = [
            row for row in self.rows
            if row["site_id"] == site
            and (rover is None or row["rover_device_id"] == rover)
            and (
                cutoff is None
                or row["gps_week"] * 604800 + row["gps_tow_s"]
                >= cutoff
            )
            and (
                upper is None
                or row["gps_week"] * 604800 + row["gps_tow_s"] < upper
            )
            and after_cursor(row)
        ]

        selected.sort(
            key=lambda r: (
                r["gps_week"],
                r["gps_tow_s"],
                r["id"],
            ),
            reverse=descending,
        )

        return selected[:limit]


class FakeAccountConnection:
    async def fetchrow(self, query, user_id):
        assert "FROM public.users" in query
        assert user_id == 1001
        return {"disabled_at": None, "role": "viewer"}


class FakeAccountPool:
    @asynccontextmanager
    async def acquire(self):
        yield FakeAccountConnection()


class FakePool:
    def __init__(self, rows):
        self.connection = FakeConnection(rows)

    @asynccontextmanager
    async def acquire(self):
        yield self.connection


def test_qa_api_contract_240_epochs(monkeypatch):
    monkeypatch.setenv("PPK_QA_SITE_ACCESS_JSON", '{"ITB-STAGING-01": ["1001"]}')
    app = FastAPI()
    app.include_router(router)
    app.state.ppk_qa_db_pool = FakePool(fixture_rows())
    app.state.db_pool = FakeAccountPool()

    token = create_access_token(
        TokenPayload(
            sub="1001",
            role="viewer",
            mfa_verified=False,
        )
    )
    headers = {"Authorization": f"Bearer {token}"}
    endpoint = "/api/v1/ppk/qa/solutions"

    with TestClient(app) as client:
        assert client.get(endpoint).status_code == 401

        rovers = client.get(
            "/api/v1/ppk/qa/rovers",
            headers=headers,
        )
        assert rovers.status_code == 200
        assert rovers.json()["rovers"] == ["ROVER-B1-02"]

        cursor = None
        collected = []
        pages = 0

        while True:
            params = {
                "site_id": "ITB-STAGING-01",
                "rover_device_id": "ROVER-B1-02",
                "time_range": "all",
                "limit": 50,
            }

            if cursor:
                params["cursor"] = cursor

            response = client.get(
                endpoint,
                params=params,
                headers=headers,
            )
            assert response.status_code == 200, response.text

            body = response.json()

            assert body["availability_status"] == "available"
            assert body["schema_version"] == "ppk.qa.solution.v1"
            assert body["api_contract_version"] == "ppk.qa.api.v1"
            assert body["operational_displacement_approved"] is False
            assert body["validation_status"] == "unvalidated"
            assert body["pagination"]["returned"] == len(body["rows"])

            for row in body["rows"]:
                assert row["vertical_datum"] == "ELLIPSOIDAL_WGS84"
                assert row["reference_type"] == "PROVISIONAL_SPP"
                assert row["validation_status"] == "unvalidated"
                assert row["rtklib_quality"] == 2
                assert row["gps_week"] == 2440
                assert row["gps_utc_offset_s"] == 18
                assert row["time_conversion_status"] == (
                    "GPS_UTC_OFFSET_18S_EPOCH_LIMITED"
                )
                assert row["observation_time_utc"] is not None

            collected.extend(body["rows"])
            pages += 1

            if not body["pagination"]["has_more"]:
                assert body["pagination"]["next_cursor"] is None
                break

            cursor = body["pagination"]["next_cursor"]
            assert cursor
            assert pages < 10

        keys = [
            (r["gps_week"], r["gps_tow_s"])
            for r in collected
        ]

        assert pages == 5
        assert len(collected) == 240
        assert len(set(keys)) == 240
        assert keys == sorted(keys)
        assert [r["base_reference_version"] for r in collected] == [
            42 if i % 2 else None for i in range(240)
        ]
        assert all(
            "base_reference_version_id" not in r
            and r["processing_job_id"] is None
            for r in collected
        )

        # Existing default ordering is preserved.
        # Newest-first pagination must return the same 240 epochs.
        newest = []
        cursor = None

        for _ in range(10):
            params = {
                "site_id": "ITB-STAGING-01",
                "rover_device_id": "ROVER-B1-02",
                "limit": 50,
                "order": "newest",
            }
            if cursor:
                params["cursor"] = cursor

            response = client.get(endpoint, params=params, headers=headers)
            assert response.status_code == 200, response.text

            body = response.json()
            assert body["applied_filters"]["order"] == "newest"
            newest.extend(body["rows"])

            cursor = body["pagination"]["next_cursor"]
            if not body["pagination"]["has_more"]:
                assert cursor is None
                break
            assert cursor

        assert newest == list(reversed(collected))

        invalid = client.get(
            endpoint,
            params={"cursor": "invalid!"},
            headers=headers,
        )
        assert invalid.status_code == 422

        other_site = client.get(
            endpoint,
            params={"site_id": "OTHER-SITE"},
            headers=headers,
        )
        assert other_site.status_code == 403
        assert "rows" not in other_site.json()



def test_qa_dynamic_wib_date_boundaries(monkeypatch):
    from datetime import timedelta

    monkeypatch.setenv(
        "PPK_QA_SITE_ACCESS_JSON",
        '{"ITB-STAGING-01": ["1001"]}',
    )

    gps_epoch = datetime(1980, 1, 6, tzinfo=timezone.utc)

    # 2026-12-01 00:00 WIB = 2026-11-30 17:00 UTC.
    start = datetime(2026, 11, 30, 17, tzinfo=timezone.utc)
    end = start + timedelta(days=1)

    rows = []

    for i, instant in enumerate([
        start - timedelta(seconds=1),
        start,
        end - timedelta(seconds=1),
        end,
    ]):
        total = int((instant - gps_epoch).total_seconds()) + 18
        week, tow = divmod(total, 604800)

        row = fixture_rows()[0].copy()
        row.update(
            id=i + 1,
            gps_week=week,
            gps_tow_s=float(tow),
        )

        rows.append(row)

    app = FastAPI()
    app.include_router(router)
    app.state.ppk_qa_db_pool = FakePool(rows)
    app.state.db_pool = FakeAccountPool()

    token = create_access_token(
        TokenPayload(
            sub="1001",
            role="viewer",
            mfa_verified=False,
        )
    )

    headers = {"Authorization": f"Bearer {token}"}
    endpoint = "/api/v1/ppk/qa/solutions"

    params = {
        "site_id": "ITB-STAGING-01",
        "rover_device_id": "ROVER-B1-02",
        "from_date": "2026-12-01",
        "to_date": "2026-12-01",
        "time_range": "all",
        "order": "oldest",
    }

    with TestClient(app) as client:
        response = client.get(
            endpoint, params=params, headers=headers
        )

        assert response.status_code == 200, response.text

        body = response.json()

        assert body["operational_displacement_approved"] is False

        assert body["applied_filters"]["from_date"] == "2026-12-01"
        assert body["applied_filters"]["to_date"] == "2026-12-01"

        actual = [
            (r["gps_week"], r["gps_tow_s"])
            for r in body["rows"]
        ]

        expected = [
            (r["gps_week"], r["gps_tow_s"])
            for r in rows[1:3]
        ]

        assert actual == expected

        for invalid in [
            {"from_date": "2026-12-02"},
            {"from_date": "invalid"},
            {"to_date": "2026-02-30"},
            {"time_range": "7d"},
            {"order": "invalid"},
            {"to_date": "2027-01-02"},
        ]:
            response = client.get(
                endpoint,
                params={**params, **invalid},
                headers=headers,
            )

            assert response.status_code == 422

        response = client.get(
            endpoint,
            params={
                k: v for k, v in params.items()
                if k != "to_date"
            },
            headers=headers,
        )

        assert response.status_code == 422
