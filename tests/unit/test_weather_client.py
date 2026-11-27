"""Kiểm thử đơn vị cho `OpenMeteoClient`, `WeatherRequest` và `AirQualityRequest`."""

from unittest.mock import MagicMock

import httpx
import pytest
from pydantic import ValidationError

from vnpost_agent_lab.core.schemas import AirQualityRequest, WeatherRequest
from vnpost_agent_lab.integrations.weather.open_meteo_client import (
    OpenMeteoClient,
    OpenMeteoError,
)


def _json_response(status: int, payload: object = None) -> httpx.Response:
    return httpx.Response(status, json=payload, request=httpx.Request("GET", "https://example.com"))


def test_weather_request_validation() -> None:
    req = WeatherRequest(city="  Hà Nội  ", forecast_days=3)
    assert req.city == "Hà Nội"
    assert req.forecast_days == 3

    with pytest.raises(ValidationError):
        WeatherRequest(city="   ")
    with pytest.raises(ValidationError):
        WeatherRequest(city="Hà Nội", forecast_days=10)


def test_geocode_valid_city() -> None:
    http_client = MagicMock(spec=httpx.Client)
    http_client.get.return_value = _json_response(
        200,
        {"results": [{"name": "Hà Nội", "latitude": 21.0245, "longitude": 105.8412}]},
    )

    with OpenMeteoClient(http_client=http_client) as client:
        result = client.geocode_city("Hà Nội")

    assert result["name"] == "Hà Nội"
    assert result["latitude"] == 21.0245
    http_client.close.assert_not_called()


def test_geocode_empty_or_not_found() -> None:
    http_client = MagicMock(spec=httpx.Client)
    client = OpenMeteoClient(http_client=http_client)

    with pytest.raises(OpenMeteoError, match="không được để trống"):
        client.geocode_city("   ")

    http_client.get.return_value = _json_response(200, {"results": []})
    with pytest.raises(OpenMeteoError, match="Không tìm thấy"):
        client.geocode_city("UnknownCity")


def test_geocode_http_or_timeout_error() -> None:
    http_client = MagicMock(spec=httpx.Client)
    client = OpenMeteoClient(http_client=http_client)

    http_client.get.side_effect = httpx.TimeoutException("timeout")
    with pytest.raises(OpenMeteoError, match="lỗi kết nối/HTTP"):
        client.geocode_city("Hà Nội")

    http_client.get.side_effect = None
    http_client.get.return_value = _json_response(500)
    with pytest.raises(OpenMeteoError, match="500"):
        client.geocode_city("Hà Nội")


def test_fetch_forecast_success() -> None:
    http_client = MagicMock(spec=httpx.Client)
    http_client.get.return_value = _json_response(
        200,
        {
            "timezone": "Asia/Bangkok",
            "current": {"temperature_2m": 25.0},
            "daily": {"temperature_2m_max": [28.0]},
        },
    )

    result = OpenMeteoClient(http_client=http_client).fetch_forecast(21.0, 105.8, forecast_days=1)
    assert result["data_source"] == "Open-Meteo"
    assert result["current"]["temperature_2m"] == 25.0


def test_air_quality_request_validation() -> None:
    req = AirQualityRequest(city="  Hà Nội  ")
    assert req.city == "Hà Nội"

    with pytest.raises(ValidationError):
        AirQualityRequest(city="   ")


def test_fetch_air_quality_success() -> None:
    http_client = MagicMock(spec=httpx.Client)
    http_client.get.return_value = _json_response(
        200,
        {
            "timezone": "Asia/Bangkok",
            "current": {"us_aqi": 72, "pm2_5": 21.5, "uv_index": 4.0},
            "current_units": {"us_aqi": "USAQI", "pm2_5": "μg/m³"},
        },
    )

    result = OpenMeteoClient(http_client=http_client).fetch_air_quality(21.0, 105.8)
    assert result["data_source"] == "Open-Meteo Air Quality"
    assert result["current"]["us_aqi"] == 72
    assert result["current"]["pm2_5"] == 21.5
