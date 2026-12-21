import httpx
from fastapi.testclient import TestClient

from reroute import api, external
from reroute.pipeline import routes


def test_trip_map_draws_road_paths_not_straight_lines(monkeypatch):
    monkeypatch.setenv("REROUTE_KAKAO_REST_KEY", "fake-key-for-test")
    monkeypatch.setattr(routes, "allowed", lambda: True)
    monkeypatch.setattr(external, "_CACHE", {})
    calls = []

    def get(url, **kwargs):
        calls.append(kwargs["params"])
        if kwargs["params"]["destination"].startswith("126.9"):  # 두 번째 구간은 길을 못 찾음
            return httpx.Response(200, request=httpx.Request("GET", url), json={"routes": [{"result_code": 104}]})
        roads = [{"vertexes": [126.49, 33.50, 126.50, 33.49]}, {"vertexes": [126.51, 33.48]}]
        return httpx.Response(200, request=httpx.Request("GET", url), json={"routes": [{"sections": [{"roads": roads}], "summary": {"duration": 601, "distance": 4100}}]})

    monkeypatch.setattr(routes.httpx, "get", get)
    res = TestClient(api.app).post("/trip/paths", json={"points": [[33.50, 126.49], [33.48, 126.51], [33.40, 126.90]]})
    assert res.status_code == 200
    assert res.json()["paths"] == [[[33.5, 126.49], [33.49, 126.5], [33.48, 126.51]], None]  # 못 찾으면 직선으로 대신하지 않음
    assert res.json()["legs"] == [{"minutes": 11, "meters": 4100}, None]
    assert len(calls) == 2
    assert calls[0]["origin"] == "126.49,33.5"

    monkeypatch.setattr(routes, "allowed", lambda: False)  # CI·상한: 외부 호출 없이 빈 경로
    monkeypatch.setattr(external, "_CACHE", {})
    assert TestClient(api.app).post("/trip/paths", json={"points": [[33.5, 126.49], [33.48, 126.51]]}).json() == {"paths": [None]}
    assert TestClient(api.app).post("/trip/paths", json={"points": [[33.5, 126.49]]}).status_code == 422
