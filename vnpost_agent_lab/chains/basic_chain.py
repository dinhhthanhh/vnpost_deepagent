"""Các pipeline tuyến tính sử dụng LCEL và `with_structured_output`."""

from langchain_core.language_models import BaseChatModel
from langchain_core.output_parsers import StrOutputParser
from langchain_core.runnables import Runnable

from vnpost_agent_lab.core.prompts import CHAT_PROMPT
from vnpost_agent_lab.core.schemas import WeatherReport


def build_basic_chain(model: BaseChatModel) -> Runnable:
    """Tạo chuỗi xử lý văn bản đơn giản: Prompt -> Model -> StrOutputParser."""
    return CHAT_PROMPT | model | StrOutputParser()


def build_structured_chain(model: BaseChatModel) -> Runnable:
    """Tạo chuỗi trích xuất dữ liệu có cấu trúc theo schema `WeatherReport`."""
    return CHAT_PROMPT | model.with_structured_output(WeatherReport)
