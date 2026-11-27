"""Kiểm thử đơn vị cho chuỗi LCEL và `with_structured_output`."""

from langchain.messages import AIMessage
from langchain_core.messages import BaseMessage

from tests.conftest import FakeChatModel
from vnpost_agent_lab.chains.basic_chain import build_basic_chain, build_structured_chain
from vnpost_agent_lab.core.schemas import WeatherReport


def test_basic_lcel_chain_returns_string() -> None:
    model = FakeChatModel(responder=lambda _m: AIMessage(content="Thời tiết là trạng thái khí quyển."))
    chain = build_basic_chain(model)
    output = chain.invoke({"question": "Thời tiết là gì?"})
    assert isinstance(output, str)
    assert "khí quyển" in output


def test_structured_chain_returns_weather_report() -> None:
    def responder(_msgs: list[BaseMessage]) -> AIMessage:
        return AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "WeatherReport",
                    "args": {
                        "city": "Hà Nội",
                        "temperature_c": 22.0,
                        "humidity_percent": 65.0,
                        "wind_kmh": 5.0,
                        "summary": "Trời mát mẻ.",
                    },
                    "id": "call_report_1",
                    "type": "tool_call",
                }
            ],
        )

    chain = build_structured_chain(FakeChatModel(responder=responder))
    output = chain.invoke({"question": "Báo cáo thời tiết Hà Nội"})
    assert isinstance(output, WeatherReport)
    assert output.city == "Hà Nội"
    assert output.temperature_c == 22.0
