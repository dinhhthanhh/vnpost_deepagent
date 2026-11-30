"""Định nghĩa các công cụ tra cứu thời tiết, chất lượng không khí và tùy chọn cá nhân."""

from typing import Annotated, Any

from langchain.tools import ToolRuntime, tool
from pydantic import Field, StringConstraints

from vnpost_agent_lab.config.settings import get_settings
from vnpost_agent_lab.integrations.weather.open_meteo_client import OpenMeteoClient

PREFERENCES_NAMESPACE = ("user_preferences",)
CityName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


def create_weather_client() -> OpenMeteoClient:
    """Khởi tạo bộ kết nối tới dịch vụ dữ liệu khí tượng với thời gian chờ theo cấu hình."""
    return OpenMeteoClient(timeout=get_settings().weather_api_timeout)


def _get_user_id(runtime: ToolRuntime) -> str:
    """Lấy mã định danh người dùng từ metadata của lượt chạy hoặc dùng giá trị mặc định."""
    metadata = runtime.config.get("metadata") or {}
    return str(metadata.get("user_id") or get_settings().default_user_id)


@tool
def get_weather_forecast(
    city: Annotated[CityName, Field(description='Tên thành phố cần tra cứu, ví dụ "Hà Nội".')],
    forecast_days: Annotated[int, Field(ge=1, le=7, description="Số ngày dự báo (1-7).")] = 1,
) -> dict[str, Any]:
    """Lấy thời tiết hiện tại và dự báo từ 1 đến 7 ngày cho một thành phố."""
    with create_weather_client() as client:
        location = client.geocode_city(city)
        forecast = client.fetch_forecast(location["latitude"], location["longitude"], forecast_days)
        return {**forecast, "location": location}


@tool
def get_air_quality(
    city: Annotated[CityName, Field(description='Tên thành phố cần tra cứu, ví dụ "Hà Nội".')],
) -> dict[str, Any]:
    """Lấy các chỉ số chất lượng không khí hiện tại (AQI, bụi mịn, Ozone, UV) tại một thành phố."""
    with create_weather_client() as client:
        location = client.geocode_city(city)
        air_quality = client.fetch_air_quality(location["latitude"], location["longitude"])
        return {**air_quality, "location": location}


@tool
def get_default_city(runtime: ToolRuntime) -> str:
    """Đọc tên thành phố mặc định đã lưu của người dùng hiện tại từ bộ nhớ dài hạn."""
    if runtime.store is None:
        return "Bộ nhớ dài hạn chưa được cấu hình."
    record = runtime.store.get(PREFERENCES_NAMESPACE, _get_user_id(runtime))
    if record and record.value.get("default_city"):
        return f"Thành phố mặc định của người dùng là: {record.value['default_city']}"
    return "Người dùng chưa lưu thành phố mặc định nào."


@tool
def save_default_city(
    city: Annotated[CityName, Field(description='Tên thành phố muốn lưu, ví dụ "Đà Nẵng".')],
    runtime: ToolRuntime,
) -> str:
    """Lưu tên thành phố mặc định cho người dùng hiện tại vào bộ nhớ dài hạn."""
    if runtime.store is None:
        return "Bộ nhớ dài hạn chưa được cấu hình."
    runtime.store.put(PREFERENCES_NAMESPACE, _get_user_id(runtime), {"default_city": city})
    return f"Đã lưu '{city}' làm thành phố mặc định."


weather_tools = [get_weather_forecast, get_air_quality, get_default_city, save_default_city]
