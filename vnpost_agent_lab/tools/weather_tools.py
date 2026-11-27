"""Định nghĩa các LangChain tool cho thời tiết, chất lượng không khí và tùy chọn người dùng."""

from typing import Any

from langchain.tools import ToolRuntime, tool

from vnpost_agent_lab.config.settings import get_settings
from vnpost_agent_lab.core.schemas import AirQualityRequest, UserContext, WeatherRequest
from vnpost_agent_lab.integrations.weather.open_meteo_client import OpenMeteoClient

PREFERENCES_NAMESPACE = ("user_preferences",)


def create_weather_client() -> OpenMeteoClient:
    """Tạo client kết nối Open-Meteo theo cấu hình timeout hiện hành."""
    return OpenMeteoClient(timeout=get_settings().weather_api_timeout)


@tool(args_schema=WeatherRequest)
def get_weather_forecast(
    city: str,
    forecast_days: int = 1,
    *,
    runtime: ToolRuntime[UserContext],
) -> dict[str, Any]:
    """Lấy thời tiết hiện tại và dự báo 1-7 ngày từ Open-Meteo cho một thành phố."""
    if runtime.stream_writer is not None:
        runtime.stream_writer(f"Đang tra cứu dữ liệu Open-Meteo cho '{city}' ({forecast_days} ngày)...")

    with create_weather_client() as client:
        location = client.geocode_city(city)
        forecast = client.fetch_forecast(location["latitude"], location["longitude"], forecast_days)
        forecast["location"] = location
        return forecast


@tool(args_schema=AirQualityRequest)
def get_air_quality(
    city: str,
    *,
    runtime: ToolRuntime[UserContext],
) -> dict[str, Any]:
    """Lấy chỉ số chất lượng không khí hiện tại (AQI, bụi mịn PM2.5, PM10, Ozone, tia UV) cho một thành phố."""
    if runtime.stream_writer is not None:
        runtime.stream_writer(f"Đang tra cứu chất lượng không khí Open-Meteo cho '{city}'...")

    with create_weather_client() as client:
        location = client.geocode_city(city)
        air_quality = client.fetch_air_quality(location["latitude"], location["longitude"])
        air_quality["location"] = location
        return air_quality


@tool
def get_default_city(runtime: ToolRuntime[UserContext]) -> str:
    """Đọc thành phố mặc định của người dùng hiện tại từ bộ nhớ dài hạn."""
    if runtime.store is None:
        return "Bộ nhớ dài hạn chưa được cấu hình."

    record = runtime.store.get(PREFERENCES_NAMESPACE, runtime.context.user_id)
    if record and record.value.get("default_city"):
        return f"Thành phố mặc định của người dùng là: {record.value['default_city']}"
    return "Người dùng chưa lưu thành phố mặc định nào."


@tool
def save_default_city(city: str, runtime: ToolRuntime[UserContext]) -> str:
    """Lưu thành phố mặc định của người dùng hiện tại vào bộ nhớ dài hạn."""
    cleaned_city = city.strip()
    if not cleaned_city:
        raise ValueError("Tên thành phố không được để trống.")
    if runtime.store is None:
        return "Bộ nhớ dài hạn chưa được cấu hình."

    runtime.store.put(PREFERENCES_NAMESPACE, runtime.context.user_id, {"default_city": cleaned_city})
    return f"Đã lưu '{cleaned_city}' làm thành phố mặc định."


weather_tools = [get_weather_forecast, get_air_quality, get_default_city, save_default_city]
