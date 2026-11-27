"""HTTP client kết nối Open-Meteo API (thời tiết và chất lượng không khí), tách biệt với tầng Tool."""

from typing import Any

import httpx

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
AIR_QUALITY_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"


class OpenMeteoError(RuntimeError):
    """Ngoại lệ phát sinh khi truy vấn Open-Meteo API thất bại."""


class OpenMeteoClient:
    """Client tra cứu tọa độ địa lý, dự báo thời tiết và chất lượng không khí từ Open-Meteo."""

    def __init__(self, http_client: httpx.Client | None = None, timeout: float = 10.0) -> None:
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(timeout=timeout)

    def __enter__(self) -> "OpenMeteoClient":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def close(self) -> None:
        """Đóng kết nối HTTP nếu client do đối tượng này tự khởi tạo."""
        if self._owns_client:
            self._client.close()

    def _get_json(self, url: str, params: dict[str, Any], label: str) -> dict[str, Any]:
        try:
            response = self._client.get(url, params=params)
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPError as exc:
            raise OpenMeteoError(f"{label} lỗi kết nối/HTTP: {exc}") from exc
        except ValueError as exc:
            raise OpenMeteoError(f"{label} trả về JSON không hợp lệ.") from exc

        if not isinstance(data, dict):
            raise OpenMeteoError(f"{label} trả về dữ liệu sai định dạng.")
        return data

    def geocode_city(self, city: str) -> dict[str, Any]:
        """Tìm tọa độ vĩ độ/kinh độ từ tên thành phố."""
        cleaned_city = city.strip()
        if not cleaned_city:
            raise OpenMeteoError("Tên thành phố không được để trống.")

        data = self._get_json(
            GEOCODING_URL,
            {"name": cleaned_city, "count": 1, "language": "vi", "format": "json"},
            "Geocoding",
        )
        results = data.get("results") or []
        if not results:
            raise OpenMeteoError(f"Không tìm thấy thành phố: '{cleaned_city}'")

        first = results[0]
        if "latitude" not in first or "longitude" not in first:
            raise OpenMeteoError(f"Thiếu tọa độ cho thành phố: '{cleaned_city}'")

        return {
            "name": first.get("name", cleaned_city),
            "latitude": float(first["latitude"]),
            "longitude": float(first["longitude"]),
            "timezone": first.get("timezone", "UTC"),
        }

    def fetch_forecast(
        self, latitude: float, longitude: float, forecast_days: int = 1
    ) -> dict[str, Any]:
        """Lấy dữ liệu thời tiết hiện tại và dự báo theo ngày."""
        days = max(1, min(forecast_days, 7))
        raw = self._get_json(
            FORECAST_URL,
            {
                "latitude": latitude,
                "longitude": longitude,
                "current": "temperature_2m,relative_humidity_2m,wind_speed_10m,weather_code",
                "daily": "temperature_2m_max,temperature_2m_min,weather_code",
                "timezone": "auto",
                "forecast_days": days,
            },
            "Forecast",
        )
        return {
            "timezone": raw.get("timezone", "UTC"),
            "current": raw.get("current", {}),
            "daily": raw.get("daily", {}),
            "data_source": "Open-Meteo",
        }

    def fetch_air_quality(self, latitude: float, longitude: float) -> dict[str, Any]:
        """Lấy các chỉ số chất lượng không khí hiện tại (AQI, PM2.5, PM10, Ozone, UV)."""
        raw = self._get_json(
            AIR_QUALITY_URL,
            {
                "latitude": latitude,
                "longitude": longitude,
                "current": "us_aqi,european_aqi,pm2_5,pm10,ozone,uv_index",
                "timezone": "auto",
            },
            "AirQuality",
        )
        return {
            "timezone": raw.get("timezone", "UTC"),
            "current": raw.get("current", {}),
            "current_units": raw.get("current_units", {}),
            "data_source": "Open-Meteo Air Quality",
        }
