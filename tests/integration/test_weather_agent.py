"""Kiểm thử tích hợp cho Weather Agent: ToolRuntime, Store, HITL, Middleware và Streaming."""

from unittest.mock import MagicMock, patch

from langchain.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.messages import BaseMessage
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from tests.conftest import FakeChatModel
from vnpost_agent_lab.agents.weather_agent import (
    build_structured_weather_agent,
    build_weather_agent,
)
from vnpost_agent_lab.core.model_factory import get_chat_model
from vnpost_agent_lab.core.schemas import UserContext, WeatherReport
from vnpost_agent_lab.integrations.weather.open_meteo_client import OpenMeteoError


def _mock_open_meteo(temperature: float = 24.0, error: Exception | None = None) -> MagicMock:
    client = MagicMock()
    client.__enter__.return_value = client
    client.__exit__.return_value = None
    if error is not None:
        client.geocode_city.side_effect = error
    else:
        client.geocode_city.return_value = {"name": "Hà Nội", "latitude": 21.0, "longitude": 105.8}
        client.fetch_forecast.return_value = {
            "current": {
                "temperature_2m": temperature,
                "relative_humidity_2m": 65.0,
                "wind_speed_10m": 4.2,
            },
            "data_source": "Open-Meteo",
        }
        client.fetch_air_quality.return_value = {
            "current": {"us_aqi": 68, "pm2_5": 19.8, "pm10": 34.0, "uv_index": 5.0},
            "current_units": {"us_aqi": "USAQI", "pm2_5": "μg/m³"},
            "data_source": "Open-Meteo Air Quality",
        }
    return client


def test_model_factory_uses_vnpost_endpoint() -> None:
    model = get_chat_model()
    assert model.model_name == "Qwen/Qwen3.8-27B-FP8"
    assert model.openai_api_base == "https://ai.vnpost.vn/vllm-qwen38-27b/v1"


def test_weather_question_streams_progress_and_content_blocks() -> None:
    def responder(msgs: list[BaseMessage]) -> AIMessage:
        if isinstance(msgs[-1], ToolMessage):
            return AIMessage(content="Hà Nội 24°C (Open-Meteo)")
        return AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "get_weather_forecast",
                    "args": {"city": "Hà Nội", "forecast_days": 1},
                    "id": "call_wx",
                    "type": "tool_call",
                }
            ],
        )

    agent = build_weather_agent(FakeChatModel(responder=responder))
    context = UserContext(user_id="user_stream")

    with patch(
        "vnpost_agent_lab.tools.weather_tools.create_weather_client",
        return_value=_mock_open_meteo(24.0),
    ):
        events = list(
            agent.stream(
                {"messages": [HumanMessage("Thời tiết Hà Nội?")]},
                config={"configurable": {"thread_id": "t_stream"}},
                context=context,
                stream_mode=["updates", "custom"],
            )
        )

    custom_messages = [payload for mode, payload in events if mode == "custom"]
    assert any("Đang tra cứu dữ liệu Open-Meteo" in str(m) for m in custom_messages)

    model_updates = [
        payload["model"]
        for mode, payload in events
        if mode == "updates" and isinstance(payload.get("model"), dict)
    ]
    final_msg = model_updates[-1]["messages"][-1]
    assert final_msg.content_blocks[0]["text"] == "Hà Nội 24°C (Open-Meteo)"


def test_parallel_weather_and_air_quality_tool_calls() -> None:
    def responder(msgs: list[BaseMessage]) -> AIMessage:
        if isinstance(msgs[-1], ToolMessage):
            tool_msgs = [m for m in msgs if isinstance(m, ToolMessage)]
            assert len(tool_msgs) == 2
            return AIMessage(content="Hà Nội 24°C, AQI 68 (trung bình), có thể chạy bộ nhẹ.")
        return AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "get_weather_forecast",
                    "args": {"city": "Hà Nội", "forecast_days": 1},
                    "id": "call_wx_parallel",
                    "type": "tool_call",
                },
                {
                    "name": "get_air_quality",
                    "args": {"city": "Hà Nội"},
                    "id": "call_aqi_parallel",
                    "type": "tool_call",
                },
            ],
        )

    agent = build_weather_agent(FakeChatModel(responder=responder))
    with patch(
        "vnpost_agent_lab.tools.weather_tools.create_weather_client",
        return_value=_mock_open_meteo(24.0),
    ):
        events = list(
            agent.stream(
                {"messages": [HumanMessage("Hà Nội hôm nay có nên chạy bộ ngoài trời không?")]},
                config={"configurable": {"thread_id": "t_parallel"}},
                context=UserContext(user_id="user_parallel"),
                stream_mode=["updates", "custom"],
            )
        )

    custom_messages = [str(payload) for mode, payload in events if mode == "custom"]
    assert any("dữ liệu Open-Meteo" in m for m in custom_messages)
    assert any("chất lượng không khí Open-Meteo" in m for m in custom_messages)

    model_updates = [
        payload["model"]
        for mode, payload in events
        if mode == "updates" and isinstance(payload.get("model"), dict)
    ]
    assert "chạy bộ" in model_updates[-1]["messages"][-1].content


def test_hitl_approval_and_long_term_store_across_threads() -> None:
    shared_store = InMemoryStore()
    context = UserContext(user_id="user_01")

    save_model = FakeChatModel(
        responder=lambda msgs: (
            AIMessage(content="Đã lưu thành phố mặc định.")
            if isinstance(msgs[-1], ToolMessage)
            else AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "save_default_city",
                        "args": {"city": "Đà Nẵng"},
                        "id": "call_save",
                        "type": "tool_call",
                    }
                ],
            )
        )
    )
    agent_session_1 = build_weather_agent(save_model, store=shared_store)
    cfg_1 = {"configurable": {"thread_id": "thread_1"}}

    first_step = agent_session_1.invoke(
        {"messages": [HumanMessage("Lưu thành phố mặc định Đà Nẵng")]},
        config=cfg_1,
        context=context,
    )
    assert "__interrupt__" in first_step

    approved = agent_session_1.invoke(
        Command(resume={"decisions": [{"type": "approve"}]}),
        config=cfg_1,
        context=context,
    )
    assert "Đã lưu" in approved["messages"][-1].content

    read_model = FakeChatModel(
        responder=lambda msgs: (
            AIMessage(content=f"Kết quả từ store: {msgs[-1].content}")
            if isinstance(msgs[-1], ToolMessage)
            else AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "get_default_city",
                        "args": {},
                        "id": "call_get",
                        "type": "tool_call",
                    }
                ],
            )
        )
    )
    agent_session_2 = build_weather_agent(read_model, store=shared_store)
    res_new_thread = agent_session_2.invoke(
        {"messages": [HumanMessage("Thành phố mặc định của tôi là gì?")]},
        config={"configurable": {"thread_id": "thread_2"}},
        context=context,
    )
    assert "Đà Nẵng" in res_new_thread["messages"][-1].content


def test_structured_weather_agent_returns_weather_report() -> None:
    step = 0

    def responder(_msgs: list[BaseMessage]) -> AIMessage:
        nonlocal step
        step += 1
        if step == 1:
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "get_weather_forecast",
                        "args": {"city": "Hà Nội", "forecast_days": 1},
                        "id": "call_wx_struct",
                        "type": "tool_call",
                    }
                ],
            )
        return AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "WeatherReport",
                    "args": {
                        "city": "Hà Nội",
                        "temperature_c": 21.5,
                        "humidity_percent": 65.0,
                        "wind_kmh": 4.2,
                        "summary": "Trời quang, mát mẻ.",
                    },
                    "id": "call_report_out",
                    "type": "tool_call",
                }
            ],
        )

    structured_agent = build_structured_weather_agent(FakeChatModel(responder=responder))
    with patch(
        "vnpost_agent_lab.tools.weather_tools.create_weather_client",
        return_value=_mock_open_meteo(21.5),
    ):
        res = structured_agent.invoke(
            {"messages": [HumanMessage("Thời tiết Hà Nội hôm nay?")]},
            context=UserContext(user_id="user_struct"),
        )

    report = res["structured_response"]
    assert isinstance(report, WeatherReport)
    assert report.city == "Hà Nội"
    assert report.temperature_c == 21.5


def test_pii_middleware_redacts_email() -> None:
    fake = FakeChatModel(responder=lambda _m: AIMessage(content="Đã nhận."))
    agent = build_weather_agent(fake)
    agent.invoke(
        {"messages": [HumanMessage("Email tôi là user@vnpost.vn")]},
        config={"configurable": {"thread_id": "t_pii"}},
        context=UserContext(),
    )
    user_content = fake.seen_messages[0][-1].content
    assert "user@vnpost.vn" not in user_content
    assert "REDACTED" in user_content


def test_tool_error_middleware_handles_open_meteo_error() -> None:
    def responder(msgs: list[BaseMessage]) -> AIMessage:
        if isinstance(msgs[-1], ToolMessage):
            assert msgs[-1].status == "error"
            return AIMessage(content="Xin lỗi, API thời tiết đang lỗi.")
        return AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "get_weather_forecast",
                    "args": {"city": "Hà Nội", "forecast_days": 1},
                    "id": "call_err",
                    "type": "tool_call",
                }
            ],
        )

    agent = build_weather_agent(FakeChatModel(responder=responder))
    with patch(
        "vnpost_agent_lab.tools.weather_tools.create_weather_client",
        return_value=_mock_open_meteo(error=OpenMeteoError("Timeout")),
    ):
        res = agent.invoke(
            {"messages": [HumanMessage("Thời tiết Hà Nội?")]},
            config={"configurable": {"thread_id": "t_err"}},
            context=UserContext(),
        )
    assert "đang lỗi" in res["messages"][-1].content


def test_tool_call_limit_middleware_caps_loop() -> None:
    calls = 0

    def always_call_tool(_msgs: list[BaseMessage]) -> AIMessage:
        nonlocal calls
        calls += 1
        return AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "get_weather_forecast",
                    "args": {"city": "Hà Nội", "forecast_days": 1},
                    "id": f"c_{calls}",
                    "type": "tool_call",
                }
            ],
        )

    mock_client = _mock_open_meteo()
    agent = build_weather_agent(FakeChatModel(responder=always_call_tool))
    with patch("vnpost_agent_lab.tools.weather_tools.create_weather_client", return_value=mock_client):
        res = agent.invoke(
            {"messages": [HumanMessage("Lặp")]},
            config={"configurable": {"thread_id": "t_limit"}},
            context=UserContext(),
        )
    assert mock_client.geocode_city.call_count <= 4
    assert "Tool call limit" in res["messages"][-1].content


def test_summarization_middleware_triggers_over_threshold() -> None:
    def responder(msgs: list[BaseMessage]) -> AIMessage:
        if any("Messages to summarize" in str(m.content) for m in msgs):
            return AIMessage(content="Tóm tắt ngắn gọn lịch sử cũ.")
        return AIMessage(content=f"seen={len(msgs)}")

    agent = build_weather_agent(FakeChatModel(responder=responder))
    old_history = [
        HumanMessage(content=f"Câu {i}") if i % 2 == 0 else AIMessage(content=f"Đáp {i}")
        for i in range(16)
    ]
    updates = list(
        agent.stream(
            {"messages": [*old_history, HumanMessage(content="Câu mới")]},
            config={"configurable": {"thread_id": "t_sum"}},
            context=UserContext(),
            stream_mode="updates",
        )
    )
    sum_updates = [
        u["SummarizationMiddleware.before_model"]
        for u in updates
        if u.get("SummarizationMiddleware.before_model")
    ]
    assert len(sum_updates) == 1
    model_updates = [u["model"] for u in updates if isinstance(u.get("model"), dict)]
    assert model_updates[-1]["messages"][-1].content == "seen=8"
