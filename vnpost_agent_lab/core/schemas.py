"""Định nghĩa ngữ cảnh runtime và các Pydantic schema dùng cho tool, structured output."""

from dataclasses import dataclass

from pydantic import BaseModel, Field, field_validator


@dataclass(frozen=True)
class UserContext:
    """Ngữ cảnh bất biến truyền vào mỗi lượt thực thi Agent."""

    user_id: str = "default_user"


class WeatherRequest(BaseModel):
    """Schema đầu vào cho công cụ tra cứu thời tiết."""

    city: str = Field(..., min_length=1, description='Tên thành phố, ví dụ "Hà Nội".')
    forecast_days: int = Field(default=1, ge=1, le=7, description="Số ngày dự báo (từ 1 đến 7).")

    @field_validator("city")
    @classmethod
    def strip_city_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Tên thành phố không được để trống.")
        return stripped


class AirQualityRequest(BaseModel):
    """Schema đầu vào cho công cụ tra cứu chất lượng không khí."""

    city: str = Field(..., min_length=1, description='Tên thành phố, ví dụ "Hà Nội".')

    @field_validator("city")
    @classmethod
    def strip_city_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Tên thành phố không được để trống.")
        return stripped


class WeatherReport(BaseModel):
    """Báo cáo thời tiết có cấu trúc trả về từ `response_format` hoặc `with_structured_output`."""

    city: str = Field(description="Tên thành phố được báo cáo")
    temperature_c: float = Field(description="Nhiệt độ hiện tại theo độ C")
    humidity_percent: float = Field(description="Độ ẩm tương đối hiện tại (%)")
    wind_kmh: float = Field(description="Tốc độ gió hiện tại (km/h)")
    summary: str = Field(description="Tóm tắt ngắn gọn tình hình thời tiết bằng tiếng Việt")
