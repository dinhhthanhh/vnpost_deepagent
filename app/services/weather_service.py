"""Dịch vụ tra cứu thời tiết thực tế qua API Open-Meteo (không cần API key)."""

from typing import Any

import httpx

from app.core.exceptions import WeatherServiceError

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

WMO_DESCRIPTIONS: dict[int, str] = {
    0: "Trời quang đãng",
    1: "Chủ yếu quang mây",
    2: "Có mây rải rác",
    3: "Nhiều mây",
    45: "Có sương mù",
    48: "Sương mù đóng băng",
    51: "Mưa phùn nhẹ",
    53: "Mưa phùn vừa",
    55: "Mưa phùn dày",
    61: "Mưa nhỏ",
    63: "Mưa vừa",
    65: "Mưa to",
    80: "Mưa rào nhẹ",
    81: "Mưa rào vừa",
    82: "Mưa rào rất to",
    95: "Có dông",
    96: "Dông kèm mưa đá nhẹ",
    99: "Dông kèm mưa đá nặng",
}


def _describe_wmo(code: Any) -> str:
    return WMO_DESCRIPTIONS.get(int(code), f"Mã thời tiết {code}") if code is not None else "Chưa rõ"


class OpenMeteoWeatherService:
    """Adapter gọi trực tiếp Open-Meteo Geocoding và Forecast API."""

    def __init__(self, timeout: float = 10.0) -> None:
        self._timeout = timeout

    def forecast(self, city: str, *, days: int = 3) -> dict[str, Any]:
        """Lấy thời tiết hiện tại và dự báo 1–7 ngày tới cho thành phố chỉ định."""
        query = city.strip()
        if not query:
            raise WeatherServiceError("Tên thành phố không được để trống.")
        clamped_days = max(1, min(days, 7))

        try:
            with httpx.Client(timeout=self._timeout) as client:
                geo_resp = client.get(
                    GEOCODING_URL,
                    params={"name": query, "count": 1, "language": "vi", "format": "json"},
                )
                geo_resp.raise_for_status()
                results = geo_resp.json().get("results") or []
                if not results:
                    raise WeatherServiceError(f"Không tìm thấy thành phố: '{query}'.")

                loc = results[0]
                fc_resp = client.get(
                    FORECAST_URL,
                    params={
                        "latitude": loc["latitude"],
                        "longitude": loc["longitude"],
                        "current": (
                            "temperature_2m,relative_humidity_2m,"
                            "apparent_temperature,weather_code,wind_speed_10m"
                        ),
                        "daily": (
                            "weather_code,temperature_2m_max,"
                            "temperature_2m_min,precipitation_probability_max"
                        ),
                        "timezone": "auto",
                        "forecast_days": clamped_days,
                    },
                )
                fc_resp.raise_for_status()
                fc_data = fc_resp.json()
        except WeatherServiceError:
            raise
        except httpx.HTTPError as exc:
            raise WeatherServiceError(f"Lỗi kết nối dịch vụ thời tiết Open-Meteo: {exc}") from exc

        current = fc_data.get("current") or {}
        daily = fc_data.get("daily") or {}
        dates = daily.get("time") or []
        daily_items = [
            {
                "date": dates[i],
                "condition": _describe_wmo((daily.get("weather_code") or [None])[i]),
                "temp_min_c": (daily.get("temperature_2m_min") or [None])[i],
                "temp_max_c": (daily.get("temperature_2m_max") or [None])[i],
                "rain_probability_pct": (daily.get("precipitation_probability_max") or [None])[i],
            }
            for i in range(len(dates))
        ]
        return {
            "location": loc.get("name", query),
            "country": loc.get("country", ""),
            "timezone": fc_data.get("timezone", ""),
            "current": {
                "temperature_c": current.get("temperature_2m"),
                "feels_like_c": current.get("apparent_temperature"),
                "humidity_pct": current.get("relative_humidity_2m"),
                "wind_speed_kmh": current.get("wind_speed_10m"),
                "condition": _describe_wmo(current.get("weather_code")),
            },
            "daily_forecast": daily_items,
        }
